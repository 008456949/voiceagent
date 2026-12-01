"""Telephony dialers: start an outbound call that streams audio to our bot.

Media goes over Pipecat's websocket transport, which already has serializers
for Twilio, Telnyx, Plivo and Exotel. A dialer only has to ask the provider to
place the call and point its media stream at our /ws endpoint.

The mock dialer is the default. The Twilio dialer is used only when
PA_VOICE_ALLOW_REAL_CALLS=1 is set and the profile says telephony = "twilio".
"""

from __future__ import annotations

import os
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


def make_dialer(kind: str) -> Dialer:
    if kind == "twilio":
        if os.getenv("PA_VOICE_ALLOW_REAL_CALLS") != "1":
            raise RuntimeError("Real calls are disabled. Set PA_VOICE_ALLOW_REAL_CALLS=1 to enable.")
        return TwilioDialer()
    return MockDialer()
