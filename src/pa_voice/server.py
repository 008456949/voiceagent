"""HTTP + websocket server.

POST /calls                 place a call (agent API key); runs the pre-dial gate,
                            then dials on the owner's phone over Bluetooth when it is
                            connected, else over the SIP trunk ("auto"), or Twilio
POST /approvals/{id}        owner approves a soft-blocked call (owner token)
GET  /lines                 your lines (own phone, spare phone, carrier SIM at home, SIP) and which are ready
GET  /calls/{id}            the call log record
WS   /ws                    Twilio media stream for an approved call (Twilio only)

Run:  uvicorn pa_voice.server:app --port 7860
"""

from __future__ import annotations

import asyncio
import hmac
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket
from loguru import logger
from pydantic import BaseModel, Field

from pa_voice.config import AUTO_ORDER, load_policy, load_profile
from pa_voice.dialers import MockDialer, make_dialer
from pa_voice.pipeline.bot import Brief, inbound_brief
from pa_voice.policy.gate import DialRequest
from pa_voice.safety.disclosure import Disclosures
from pa_voice.service import ActiveCall, CallService
from pa_voice.store import Store, new_call_id

load_dotenv(override=False)


def _check(token: str | None, env: str) -> None:
    expected = os.getenv(env)
    if not expected or not token or not hmac.compare_digest(token, expected):
        raise HTTPException(401, "unauthorized")


def agent_auth(x_api_key: str | None = Header(default=None)) -> None:
    _check(x_api_key, "PA_VOICE_API_KEY")


def owner_auth(x_owner_token: str | None = Header(default=None)) -> None:
    _check(x_owner_token, "PA_VOICE_OWNER_TOKEN")


class CallIn(BaseModel):
    to: str
    purpose: str = Field(min_length=5, max_length=300)
    consent_basis: str | None = None
    objective: str = ""
    facts: list[str] = []
    settle_for: str = ""
    boundaries: list[str] = []
    safe_values: list[str] = []
    recipient_timezone: str | None = None
    expected_call: bool = False
    line: str | None = None  # a line name from GET /lines, or "auto" (your own number)


class ApprovalIn(BaseModel):
    approved_by: str
    reason: str = ""


def call_state(service: CallService, call):
    from pa_voice.pipeline.guards import CallState

    return CallState(
        call_id=call.call_id,
        to_e164=call.e164,
        owner=service.profile.owner,
        disclosures=Disclosures(service.profile.owner, call.brief.purpose, service.policy.record_calls,
                                inbound=call.brief.inbound),
        store=service.store,
        secrets=service.secrets,
        safe_values=tuple(call.brief.safe_values),
    )


def make_sip_connection(sip):
    from pipecat.transports.sip.connection import SIPConnection

    return SIPConnection(
        user=sip.user,
        domain=sip.domain,
        password=os.environ[sip.password_env],
        transport=sip.transport,
        reg_interval=sip.reg_interval,
        audio_codecs=("PCMU/8000/1", "PCMA/8000/1"),
    )


def make_sip_transport(sip, connection=None):
    """Pipecat's native SIP endpoint, registered with the trunk account."""
    from pipecat.transports.sip.transport import SIPParams, SIPTransport

    connection = connection or make_sip_connection(sip)
    return SIPTransport(
        connection,
        SIPParams(audio_in_enabled=True, audio_out_enabled=True, auto_answer=False, trunk=sip.domain),
    )


async def _run(service: CallService, call_id: str, make_transport, sample_rate: int, dial_out=None,
               merge_number: str | None = None) -> None:
    from pa_voice.pipeline.bot import run_bot

    call = service.active[call_id]
    try:
        transport = make_transport()
        state = call_state(service, call)
        state.merge_number = merge_number
        await run_bot(transport, state=state, profile=service.profile,
                      policy=service.policy, brief=call.brief, dial_out=dial_out,
                      sample_rate=sample_rate)
    except Exception as e:  # noqa: BLE001 - never leave a half-open call unlogged
        logger.exception(f"Call {call_id} failed")
        service.store.log(call_id, "outcome", outcome="failed", error=str(e))
    finally:
        service.active.pop(call_id, None)


class Lines:
    """The calling lines from the profile, ready to dial: phones and SIP accounts."""

    def __init__(self, service: CallService):
        self.service = service
        self.phones = {}  # line name -> PhoneLine
        for ln in service.profile.lines:
            if ln.kind == "bluetooth":
                from pa_voice.bridge.line import PhoneLine

                self.phones[ln.name] = PhoneLine(ln.bluetooth)

    def allowed(self):
        """Lines this server may use, per [services] telephony."""
        t = self.service.profile.services.telephony
        kinds = {"auto": ("bluetooth", "carrier", "sip", "merge"), "bluetooth": ("bluetooth",),
                 "carrier": ("carrier",), "sip": ("sip", "merge")}.get(t, ())
        return [ln for ln in self.service.profile.lines if ln.kind in kinds]

    async def ready(self, ln) -> bool:
        if ln.kind == "bluetooth":
            return await self.phones[ln.name].available()
        if ln.kind == "carrier":
            return await self.gateway_alive(ln.sip.domain)
        return True

    async def gateway_alive(self, domain: str) -> bool:
        from pa_voice.carrier.probe import gateway_alive

        host, _, port = domain.partition(":")
        return await gateway_alive(host, int(port or 5060))

    async def status(self) -> list[dict]:
        return [{"name": ln.name, "kind": ln.kind, "number": ln.number, "ready": await self.ready(ln)}
                for ln in self.allowed()]

    async def pick(self, name: str | None, number: str):
        """The named line, or for "auto" the best ready line showing `number`:
        a phone in Bluetooth range first, then your SIM at home (carrier), then SIP."""
        allowed = self.allowed()
        if name and name != "auto":
            ln = next((x for x in allowed if x.name == name), None)
            if ln is None:
                return None, f"line {name!r} is not enabled"
            if not await self.ready(ln):
                why = {"bluetooth": "is not connected over Bluetooth",
                       "carrier": "is not ready: the home gateway did not answer"}.get(ln.kind, "is not ready")
                return None, f"{ln.kind} line {name!r} {why}"
            return ln, ""
        # Never "merge" automatically: it needs you to tap Add call and Merge.
        mine = [x for x in allowed if x.number == number and x.kind != "merge"]
        for ln in sorted(mine, key=lambda x: AUTO_ORDER[x.kind]):
            if await self.ready(ln):
                return ln, ""
        return None, f"no ready line shows {number}"


async def run_line_call(service: CallService, lines: Lines, call_id: str) -> None:
    from pa_voice.bridge.line import SAMPLE_RATE

    call = service.active[call_id]
    ln, why = await lines.pick(call.request.line, call.caller_id)
    if ln is None:
        service.store.log(call_id, "outcome", outcome="failed", error=why)
        service.active.pop(call_id, None)
        return
    service.store.log(call_id, "line", line=ln.name, kind=ln.kind, number=ln.number)
    if ln.kind == "bluetooth":
        phone = lines.phones[ln.name]
        await _run(service, call_id, lambda: phone.transport(dial=call.e164), SAMPLE_RATE)
    elif ln.kind == "merge":
        # Ring the owner's own phone; they add the gate-approved number and merge.
        via = service.profile.line(ln.via)
        await _run(service, call_id, lambda: make_sip_transport(via.sip), 8000,
                   dial_out=service.profile.owner.mobile_number, merge_number=call.e164)
    else:
        await _run(service, call_id, lambda: make_sip_transport(ln.sip), 8000, dial_out=call.e164)


async def run_sip_call(service: CallService, call_id: str) -> None:
    """Back-compat entry point: dial on the configured lines."""
    await run_line_call(service, Lines(service), call_id)


def _number_from_sip(uri: str | None) -> str:
    import re

    m = re.search(r"(\+?\d{7,15})@", uri or "")
    if not m:
        return ""
    d = m.group(1)
    return d if d.startswith("+") else ("+1" + d[-10:] if len(d) >= 10 else d)


async def serve_sip_inbound(service: CallService, ln) -> None:
    """Answer calls forwarded to a SIP line: your carrier forwards the calls you
    miss to this account's number, and the agent takes a message.

    One registration, one call at a time; after each call it re-registers.
    """
    from pa_voice.pipeline.bot import run_bot

    while True:
        call_id = new_call_id()
        brief = inbound_brief()
        connection = make_sip_connection(ln.sip)
        transport = make_sip_transport(ln.sip, connection)
        req = DialRequest(to="unknown", purpose=brief.purpose, requested_by="inbound", line=ln.name)
        call = ActiveCall(call_id, req, brief, "", ln.number)
        state = call_state(service, call)

        @connection.event_handler("incoming")
        async def on_incoming(connection, data, call=call, state=state):
            number = _number_from_sip(data.get("sipFrom"))
            if service.active:
                logger.info(f"Forwarded call from {number or 'unknown'} while busy; declining")
                await connection.reject()
                return
            state.to_e164 = call.e164 = number or "unknown"
            service.store.log(call.call_id, "request", direction="inbound", caller=number, line=ln.name)
            service.active[call.call_id] = call
            await connection.answer()

        try:
            await run_bot(transport, state=state, profile=service.profile, policy=service.policy,
                          brief=brief, sample_rate=8000)
        except Exception as e:  # noqa: BLE001 - keep listening after a bad call
            logger.exception(f"Inbound SIP call {call_id} failed")
            service.store.log(call_id, "outcome", outcome="failed", error=str(e))
            await asyncio.sleep(5)
        finally:
            service.active.pop(call_id, None)


async def answer_on_phone(service: CallService, line, ln, call_path: str, number: str) -> None:
    """Take a call the owner let ring: fixed greeting, take a message, log it."""
    from pa_voice.bridge.line import SAMPLE_RATE

    call_id = new_call_id()
    brief = inbound_brief(number)
    req = DialRequest(to=number or "unknown", purpose=brief.purpose, requested_by="inbound", line=ln.name)
    service.store.log(call_id, "request", direction="inbound", caller=number, line=ln.name)
    service.active[call_id] = ActiveCall(call_id, req, brief, number, ln.number)
    await _run(service, call_id, lambda: line.transport(answer_call=call_path), SAMPLE_RATE)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Inbound answering needs a live D-Bus connection to each phone from startup,
    # and a standing SIP registration for each line that takes forwarded calls.
    lines = getattr(app.state.service, "line", None)
    listeners = [
        asyncio.create_task(serve_sip_inbound(app.state.service, ln))
        for ln in (lines.allowed() if lines else ())
        if ln.kind in ("sip", "carrier") and ln.sip.answer_incoming
    ]
    for ln in lines.allowed() if lines else ():
        if ln.kind == "bluetooth" and ln.bluetooth.answer_incoming:
            phone = lines.phones[ln.name]
            if not await phone.available():
                logger.warning(f"Inbound answering is on for {ln.name!r}, but the phone is not connected yet")
    yield
    for t in listeners:
        t.cancel()


def create_app(service: CallService | None = None) -> FastAPI:
    if service is None:
        profile, policy = load_profile(), load_policy()
        service = CallService(
            profile=profile,
            policy=policy,
            store=Store(os.getenv("PA_VOICE_DB", "pa_voice.db")),
            dialer=MockDialer(),
            secrets=tuple(s for s in os.getenv("PA_VOICE_SECRETS", "").split(",") if s),
        )
        lines = Lines(service)
        launch = None
        if profile.services.telephony in ("auto", "bluetooth", "carrier", "sip"):
            launch = lambda cid: run_line_call(service, lines, cid)
        service.dialer = make_dialer(profile.services.telephony, launch=launch)
        service.line = lines
        for ln in lines.allowed():
            if ln.kind == "bluetooth" and ln.bluetooth.answer_incoming:
                phone = lines.phones[ln.name]
                phone.watch_incoming(
                    lambda path, number, phone=phone, ln=ln: answer_on_phone(service, phone, ln, path, number),
                    busy=lambda: bool(service.active),
                )
    app = FastAPI(title="PA voice agent", lifespan=_lifespan)
    app.state.service = service

    @app.post("/calls", dependencies=[Depends(agent_auth)])
    async def place_call(body: CallIn):
        req = DialRequest(
            to=body.to,
            purpose=body.purpose,
            consent_basis=body.consent_basis,
            recipient_timezone=body.recipient_timezone,
            expected_call=body.expected_call,
            requested_by="api",
            line=body.line,
        )
        brief = Brief(body.purpose, body.objective, body.facts, body.settle_for, body.boundaries, body.safe_values)
        p = service.place_call(req, brief)
        return {
            "call_id": p.call_id,
            "decision": p.decision.value,
            "reasons": p.reasons,
            "approval_id": p.approval_id,
            "provider_call_id": p.provider_call_id,
        }

    @app.post("/approvals/{approval_id}", dependencies=[Depends(owner_auth)])
    async def approve(approval_id: str, body: ApprovalIn):
        if approval_id not in service.pending:
            raise HTTPException(404, "no such pending call")
        p = service.approve(approval_id, body.approved_by, body.reason)
        return {"call_id": p.call_id, "decision": p.decision.value, "reasons": p.reasons}

    @app.get("/lines", dependencies=[Depends(agent_auth)])
    async def list_lines():
        """Which lines can call right now, and the number each one shows."""
        lines = service.line
        return {"lines": await lines.status() if lines else [], "default": service.profile.default_caller_id}

    @app.get("/calls/{call_id}", dependencies=[Depends(agent_auth)])
    def get_call(call_id: str):
        rec = service.store.call_record(call_id)
        if not rec.get("gate"):
            raise HTTPException(404, "no such call")
        return rec

    @app.websocket("/ws")
    async def media_stream(websocket: WebSocket):
        from pipecat.runner.utils import parse_telephony_websocket
        from pipecat.serializers.twilio import TwilioFrameSerializer
        from pipecat.transports.websocket.fastapi import (
            FastAPIWebsocketParams,
            FastAPIWebsocketTransport,
        )

        from pa_voice.pipeline.bot import run_bot

        await websocket.accept()
        transport_type, call_data = await parse_telephony_websocket(websocket)
        body = call_data.get("body") or {}
        call = service.active.get(body.get("call_id", ""))
        if transport_type != "twilio" or call is None:
            # Media for a call the gate never approved: refuse it before any audio flows.
            logger.warning(f"Rejecting {transport_type} media stream for call {body.get('call_id')!r}")
            await websocket.close()
            return
        transport = FastAPIWebsocketTransport(
            websocket=websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                add_wav_header=False,
                serializer=TwilioFrameSerializer(
                    stream_sid=call_data["stream_id"],
                    call_sid=call_data["call_id"],
                    account_sid=os.getenv("TWILIO_ACCOUNT_SID"),
                    auth_token=os.getenv("TWILIO_AUTH_TOKEN"),
                ),
            ),
        )
        try:
            await run_bot(transport, state=call_state(service, call), profile=service.profile,
                          policy=service.policy, brief=call.brief)
        finally:
            service.active.pop(call.call_id, None)

    return app


app = create_app() if os.getenv("PA_VOICE_NO_APP") != "1" else None
