"""Telephony dialers: start an approved outbound call.

- "auto" (default for real calls): the owner's own phone over Bluetooth when it
  is connected, otherwise the SIP trunk. Both show the owner's mobile number.
- "bluetooth": only the owner's phone (pa_voice.bridge), on its own SIM.
- "carrier": your SIM's own Wi-Fi Calling, run by a home gateway (pa_voice.carrier);
  the bot reaches the gateway over SIP.
- "sip": the bot itself is a SIP phone, using Pipecat's native SIP transport
  (baresip), registered with a cheap SIP trunk such as VoIP.ms or Telnyx.
- TwilioDialer (optional): Twilio places the call and streams media to /ws.
- MockDialer: records the request. Used whenever real calls are not enabled.

Real dialers need PA_VOICE_ALLOW_REAL_CALLS=1.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol
from xml.sax.saxutils import quoteattr


@dataclass
class DialResult:
    provider: str
    provider_call_id: str


class Dialer(Protocol):
    name: str

    def dial(self, to: str, caller_id: str, call_id: str, record: bool) -> DialResult: ...


@dataclass
class MockDialer:
    """Records dial requests instead of placing calls. Used in tests and dev."""

    name: str = "mock"
    placed: list[dict] = field(default_factory=list)

    def dial(self, to: str, caller_id: str, call_id: str, record: bool) -> DialResult:
        self.placed.append({"to": to, "caller_id": caller_id, "call_id": call_id, "record": record})
        return DialResult("mock", f"MOCK{len(self.placed):04d}")


def stream_twiml(ws_url: str, call_id: str, to: str, caller_id: str) -> str:
    """TwiML that connects the answered call to our websocket bot."""
    return (
        "<Response><Connect>"
        f"<Stream url={quoteattr(ws_url)}>"
        f'<Parameter name="call_id" value={quoteattr(call_id)}/>'
        f'<Parameter name="to_number" value={quoteattr(to)}/>'
        f'<Parameter name="from_number" value={quoteattr(caller_id)}/>'
        "</Stream></Connect></Response>"
    )


class TwilioDialer:
    name = "twilio"

    def __init__(self, public_ws_url: str | None = None):
        from twilio.rest import Client

        self.client = Client(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"])
        self.ws_url = public_ws_url or os.environ["PUBLIC_WS_URL"]  # e.g. wss://host/ws

    def dial(self, to: str, caller_id: str, call_id: str, record: bool) -> DialResult:
        call = self.client.calls.create(
            to=to,
            from_=caller_id,
            twiml=stream_twiml(self.ws_url, call_id, to, caller_id),
            record=record,
            # Answering-machine detection; voicemail handling lands in stage 2.
            machine_detection="Enable",
            time_limit=60 * 60,
        )
        return DialResult("twilio", call.sid)


class LaunchDialer:
    """Starts the call's pipeline, which dials on its own line (SIP or the phone).

    `launch(call_id)` is supplied by the server: it builds the transport and
    runs the bot. Must be called from the event loop (the async /calls route).
    """

    def __init__(self, name: str, launch: Callable[[str], Awaitable[None]]):
        self.name = name
        self.launch = launch
        self.tasks: dict[str, asyncio.Task] = {}
        # A phone has one line: one agent call at a time.
        self.single_line = name in ("bluetooth", "carrier", "auto")

    def dial(self, to: str, caller_id: str, call_id: str, record: bool) -> DialResult:
        self.tasks[call_id] = asyncio.get_running_loop().create_task(self.launch(call_id))
        return DialResult(self.name, f"{self.name}:{call_id}")


class SipDialer(LaunchDialer):
    def __init__(self, launch: Callable[[str], Awaitable[None]]):
        super().__init__("sip", launch)


REAL = ("twilio", "sip", "bluetooth", "carrier", "auto")


def make_dialer(kind: str, launch: Callable[[str], Awaitable[None]] | None = None) -> Dialer:
    if kind in REAL:
        if os.getenv("PA_VOICE_ALLOW_REAL_CALLS") != "1":
            raise RuntimeError("Real calls are disabled. Set PA_VOICE_ALLOW_REAL_CALLS=1 to enable.")
        if kind == "twilio":
            return TwilioDialer()
        if launch is None:
            raise RuntimeError(f"{kind} dialing runs inside the server (pa_voice.server).")
        return SipDialer(launch) if kind == "sip" else LaunchDialer(kind, launch)
    return MockDialer()
