import os

import pytest
from fastapi.testclient import TestClient

from pa_voice.dialers import MockDialer, make_dialer, stream_twiml
from pa_voice.server import create_app

H = {"x-api-key": "agent-key"}
OWNER = {"x-owner-token": "owner-token"}


@pytest.fixture
def client(service, monkeypatch):
    monkeypatch.setenv("PA_VOICE_API_KEY", "agent-key")
    monkeypatch.setenv("PA_VOICE_OWNER_TOKEN", "owner-token")
    return TestClient(create_app(service))


def body(**kw):
    return {"to": "+12125551234", "purpose": "rescheduling a dentist appointment", "consent_basis": "business_line", **kw}


def test_requires_api_key(client):
    assert client.post("/calls", json=body()).status_code == 401


def test_allowed_call_dials_with_verified_caller_id(client, service, profile):
    r = client.post("/calls", json=body(), headers=H).json()
    assert r["decision"] == "allow" and r["provider_call_id"].startswith("MOCK")
    assert service.dialer.placed[0]["caller_id"] == profile.default_caller_id
    rec = client.get(f"/calls/{r['call_id']}", headers=H).json()
    assert rec["gate"]["decision"] == "allow" and rec["gate"]["policy_version"]


def test_refused_call_is_logged_and_not_dialed(client, service):
    r = client.post("/calls", json=body(to="988"), headers=H).json()
    assert r["decision"] == "refuse"
    assert service.dialer.placed == []
    assert client.get(f"/calls/{r['call_id']}", headers=H).json()["outcome"] == "refused_by_gate"


def test_soft_block_needs_owner_not_agent(client, service):
    r = client.post("/calls", json=body(consent_basis=None), headers=H).json()
    assert r["decision"] == "needs_approval" and service.dialer.placed == []
    # The agent's key can't approve.
    assert client.post(f"/approvals/{r['approval_id']}", json={"approved_by": "agent"}, headers=H).status_code == 401
    ok = client.post(f"/approvals/{r['approval_id']}", json={"approved_by": "mimi", "reason": "my plumber"}, headers=OWNER)
    assert ok.json()["decision"] == "allow"
    assert len(service.dialer.placed) == 1


def test_owner_approval_cannot_clear_hard_blocks(service):
    from pa_voice.policy.gate import DialRequest

    service.store.add_dnc("+12125551234")
    p = service.place_call(DialRequest("+12125551234", "rescheduling a dentist appointment", None))
    assert p.decision.value == "refuse"


def test_media_stream_for_unknown_call_is_rejected(client):
    import json

    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
        ws.send_text(json.dumps({"event": "start", "start": {"streamSid": "MZ1", "callSid": "CA1",
                                 "customParameters": {"call_id": "call_forged"}}}))
        from starlette.websockets import WebSocketDisconnect

        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()


def test_real_dialer_needs_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("PA_VOICE_ALLOW_REAL_CALLS", raising=False)
    with pytest.raises(RuntimeError):
        make_dialer("twilio")
    assert isinstance(make_dialer("mock"), MockDialer)


def test_twiml_escapes_values():
    import xml.etree.ElementTree as ET

    t = stream_twiml("wss://x/ws", 'c"1<', "+1", "+2")
    params = {p.get("name"): p.get("value") for p in ET.fromstring(t).iter("Parameter")}
    assert params == {"call_id": 'c"1<', "to_number": "+1", "from_number": "+2"}


def _build(profile, policy):
    from pipecat.transports.websocket.fastapi import (
        FastAPIWebsocketParams,
        FastAPIWebsocketTransport,
    )

    from pa_voice.pipeline.bot import Brief, build_pipeline
    from pa_voice.pipeline.guards import CallState
    from pa_voice.safety.disclosure import Disclosures
    from pa_voice.store import Store

    class FakeWS:  # never touched while building
        pass

    transport = FastAPIWebsocketTransport(websocket=FakeWS(), params=FastAPIWebsocketParams())
    st = CallState("c1", "+12125551234", profile.owner, Disclosures(profile.owner, "x"), Store())
    pipeline, _inbound = build_pipeline(
        transport, state=st, profile=profile, policy=policy, brief=Brief("x")
    )
    return [type(p).__name__ for p in pipeline.processors]


def test_pipeline_builds_with_paid_pipecat_services(monkeypatch, profile, policy):
    """Constructs Deepgram, Claude and ElevenLabs services (no network) and the full pipeline."""
    from dataclasses import replace

    for k in ("DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY"):
        monkeypatch.setenv(k, "test")
    paid = replace(
        profile,
        services=replace(profile.services, stt="deepgram", tts="elevenlabs"),
        voice=replace(profile.voice, provider="elevenlabs", voice_id="test-voice"),
    )
    names = _build(paid, policy)
    order = ["DeepgramSTTService", "InboundGuard", "AnthropicLLMService", "OutboundGuard",
             "ElevenLabsTTSService"]
    assert [names.index(n) for n in order] == sorted(names.index(n) for n in order)


@pytest.mark.skipif(
    os.getenv("PA_VOICE_TEST_LOCAL_MODELS") != "1",
    reason="loads Moonshine and Pocket TTS models; set PA_VOICE_TEST_LOCAL_MODELS=1",
)
def test_pipeline_builds_with_free_local_services(monkeypatch, profile, policy, tmp_path):
    """The default stack: Moonshine STT, Claude, Pocket TTS cloned from a WAV."""
    import wave
    from dataclasses import replace

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    wav = tmp_path / "voice.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * 24000)
    local = replace(profile, voice=replace(profile.voice, voice_id=str(wav)))
    assert local.services.stt == "moonshine" and local.services.tts == "pocket_tts"
    names = _build(local, policy)
    order = ["MoonshineSTTService", "InboundGuard", "AnthropicLLMService", "OutboundGuard",
             "PocketTTSService"]
    assert [names.index(n) for n in order] == sorted(names.index(n) for n in order)


async def test_sip_dialer_launches_the_call_pipeline(monkeypatch):
    import asyncio

    from pa_voice.dialers import SipDialer, make_dialer

    launched = []

    async def launch(call_id):
        launched.append(call_id)

    monkeypatch.delenv("PA_VOICE_ALLOW_REAL_CALLS", raising=False)
    with pytest.raises(RuntimeError):
        make_dialer("sip", launch)
    monkeypatch.setenv("PA_VOICE_ALLOW_REAL_CALLS", "1")
    with pytest.raises(RuntimeError):
        make_dialer("sip")  # SIP runs inside the server
    d = make_dialer("sip", launch)
    assert isinstance(d, SipDialer)
    r = d.dial("+12125551234", "+14155550100", "c1", record=True)
    assert r.provider_call_id == "sip:c1"
    await asyncio.wait_for(d.tasks["c1"], 1)
    assert launched == ["c1"]
