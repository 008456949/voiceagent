"""HTTP + websocket server.

POST /calls                 place a call (agent API key); runs the pre-dial gate
POST /approvals/{id}        owner approves a soft-blocked call (owner token)
GET  /calls/{id}            the call log record
WS   /ws                    Twilio media stream for an approved call

Run:  uvicorn pa_voice.server:app --port 7860
"""

from __future__ import annotations

import hmac
import os

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket
from loguru import logger
from pydantic import BaseModel, Field

from pa_voice.config import load_policy, load_profile
from pa_voice.dialers import make_dialer
from pa_voice.pipeline.bot import Brief
from pa_voice.policy.gate import DialRequest
from pa_voice.safety.disclosure import Disclosures
from pa_voice.service import CallService
from pa_voice.store import Store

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


class ApprovalIn(BaseModel):
    approved_by: str
    reason: str = ""


def create_app(service: CallService | None = None) -> FastAPI:
    if service is None:
        profile, policy = load_profile(), load_policy()
        service = CallService(
            profile=profile,
            policy=policy,
            store=Store(os.getenv("PA_VOICE_DB", "pa_voice.db")),
            dialer=make_dialer(profile.services.telephony),
            secrets=tuple(s for s in os.getenv("PA_VOICE_SECRETS", "").split(",") if s),
        )
    app = FastAPI(title="PA voice agent")
    app.state.service = service

    @app.post("/calls", dependencies=[Depends(agent_auth)])
    def place_call(body: CallIn):
        req = DialRequest(
            to=body.to,
            purpose=body.purpose,
            consent_basis=body.consent_basis,
            recipient_timezone=body.recipient_timezone,
            expected_call=body.expected_call,
            requested_by="api",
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
    def approve(approval_id: str, body: ApprovalIn):
        if approval_id not in service.pending:
            raise HTTPException(404, "no such pending call")
        p = service.approve(approval_id, body.approved_by, body.reason)
        return {"call_id": p.call_id, "decision": p.decision.value, "reasons": p.reasons}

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
        from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport

        from pa_voice.pipeline.bot import run_bot
        from pa_voice.pipeline.guards import CallState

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
        state = CallState(
            call_id=call.call_id,
            to_e164=call.e164,
            owner=service.profile.owner,
            disclosures=Disclosures(service.profile.owner, call.brief.purpose, service.policy.record_calls),
            store=service.store,
            secrets=service.secrets,
            safe_values=tuple(call.brief.safe_values),
        )
        try:
            await run_bot(transport, state=state, profile=service.profile, policy=service.policy, brief=call.brief)
        finally:
            service.active.pop(call.call_id, None)

    return app


app = create_app() if os.getenv("PA_VOICE_NO_APP") != "1" else None
