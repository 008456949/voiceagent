"""The Bluetooth phone bridge, with a fake phone in place of D-Bus."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pipecat.transports.base_transport import TransportParams

from pa_voice.bridge.line import PhoneLine
from pa_voice.bridge.telephony import CALL, CALL_MANAGER, CallEvent, DbusTelephony, TelephonyError
from pa_voice.bridge.transport import PhoneBridgeTransport, pick_call_nodes
from pa_voice.config import BluetoothPhone
from pa_voice.safety.disclosure import Disclosures
from tests.conftest import NOON


class FakePhone:
    def __init__(self, fail_dial=False):
        self.listeners = []
        self.log = []
        self.route = None
        self.fail_dial = fail_dial

    async def connect(self):
        self.log.append("connect")

    async def dial(self, number):
        self.log.append(("dial", number))
        if self.fail_dial:
            raise TelephonyError("no service")
        return "/ag0/call0"

    async def answer(self, call):
        self.log.append(("answer", call))

    async def hangup(self, call):
        self.log.append(("hangup", call))

    async def send_tones(self, tones):
        self.log.append(("tones", tones))

    async def set_route_audio(self, on):
        self.route = on

    def listen(self, fn):
        self.listeners.append(fn)
        return lambda: self.listeners.remove(fn)

    def emit(self, path, state, number=""):
        for fn in list(self.listeners):
            fn(CallEvent(path, state, number))


async def _nodes(address):
    return "bluez_input.AA", "bluez_output.AA"


def make_bridge(phone, **kw):
    kw.setdefault("dial", "+12125551234")
    t = PhoneBridgeTransport(phone, TransportParams(), find_nodes=_nodes, **kw)
    opened = []

    async def open_in(src):
        opened.append(("in", src))

    async def open_out(sink):
        opened.append(("out", sink))

    async def close():
        opened.append("closed")

    t._input.open_audio, t._output.open_audio = open_in, open_out
    t._input.close_audio = t._output.close_audio = close
    events = []
    for name in ("on_client_connected", "on_client_disconnected", "on_dialout_error", "on_dialout_stopped"):
        async def h(transport, data, name=name):
            events.append(name)
        t.event_handler(name)(h)
    return t, opened, events


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_outbound_call_lifecycle():
    phone = FakePhone()
    t, opened, events = make_bridge(phone)
    await t._begin()
    assert phone.log[-1] == ("dial", "+12125551234") and phone.route is True
    phone.emit("/ag0/call0", "alerting")
    phone.emit("/other/call9", "active")  # the owner's own call: never touched
    await settle()
    assert events == [] and opened == []
    phone.emit("/ag0/call0", "active")
    await settle()
    assert ("in", "bluez_input.AA") in opened and ("out", "bluez_output.AA") in opened
    assert events == ["on_client_connected"]
    await t.hangup()
    await t.hangup()  # idempotent
    assert phone.log.count(("hangup", "/ag0/call0")) == 1
    assert phone.route is False  # the owner's next call stays on the handset


async def test_far_end_hangs_up_and_no_answer():
    phone = FakePhone()
    t, _, events = make_bridge(phone)
    await t._begin()
    phone.emit("/ag0/call0", "active")
    await settle()
    phone.emit("/ag0/call0", "disconnected")
    await settle()
    assert events == ["on_client_connected", "on_client_disconnected"]
    await t.hangup()
    assert ("hangup", "/ag0/call0") not in phone.log  # already gone

    phone2 = FakePhone()
    t2, _, events2 = make_bridge(phone2)
    await t2._begin()
    phone2.emit("/ag0/call0", "removed")
    await settle()
    assert events2 == ["on_dialout_stopped"]


async def test_dial_refused_reports_error():
    phone = FakePhone(fail_dial=True)
    t, _, events = make_bridge(phone)
    await t._begin()
    await settle()
    assert events == ["on_dialout_error"] and phone.route is False


async def test_answer_mode_and_native_dtmf():
    from pipecat.audio.dtmf.types import KeypadEntry
    from pipecat.frames.frames import OutputDTMFFrame

    phone = FakePhone()
    t, _, _events = make_bridge(phone, dial=None, answer_call="/ag0/call3")
    await t._begin()
    assert ("answer", "/ag0/call3") in phone.log
    assert t._output._supports_native_dtmf()
    await t._output._write_dtmf_native(OutputDTMFFrame(button=KeypadEntry.POUND))
    assert ("tones", "#") in phone.log
    with pytest.raises(ValueError):
        PhoneBridgeTransport(phone, TransportParams(), dial="+1", answer_call="/x")


def test_pick_call_nodes():
    sources = (
        "51\talsa_input.pci\tPipeWire\ts16le 2ch 48000Hz\tSUSPENDED\n"
        "60\tbluez_output.AA_BB_CC_DD_EE_FF.1.monitor\tPipeWire\ts16le 1ch 16000Hz\tRUNNING\n"
        "61\tbluez_input.AA_BB_CC_DD_EE_FF.0\tPipeWire\ts16le 1ch 16000Hz\tRUNNING\n"
    )
    sinks = (
        "70\tbluez_output.11_22_33_44_55_66.a2dp-sink\tPipeWire\ts16le 2ch 48000Hz\tIDLE\n"
        "71\tbluez_output.AA_BB_CC_DD_EE_FF.1\tPipeWire\ts16le 1ch 16000Hz\tRUNNING\n"
    )
    assert pick_call_nodes(sources, sinks, "aa:bb:cc:dd:ee:ff") == (
        "bluez_input.AA_BB_CC_DD_EE_FF.0",
        "bluez_output.AA_BB_CC_DD_EE_FF.1",
    )
    assert pick_call_nodes(sources, sinks, "00:00:00:00:00:01") == (None, None)


def _msg(interface, member, body, path="/org/pipewire/Telephony/ag0"):
    return SimpleNamespace(interface=interface, member=member, body=body, path=path)


def test_dbus_signals_become_call_events():
    tel = DbusTelephony("pipewire")
    seen = []
    tel.listen(seen.append)
    p = "/org/pipewire/Telephony/ag0/call0"
    tel._on_message(_msg(CALL_MANAGER, "CallAdded", [p, {"State": SimpleNamespace(value="incoming"),
                                                        "LineIdentification": SimpleNamespace(value="+13105550123")}]))
    tel._on_message(_msg(CALL, "PropertyChanged", ["State", SimpleNamespace(value="active")], path=p))
    tel._on_message(_msg(CALL, "PropertyChanged", ["Name", SimpleNamespace(value="x")], path=p))
    tel._on_message(_msg(CALL_MANAGER, "CallRemoved", [p]))
    assert seen == [
        CallEvent(p, "incoming", "+13105550123"),
        CallEvent(p, "active", "+13105550123"),
        CallEvent(p, "removed", "+13105550123"),
    ]


async def test_gateway_is_picked_by_address():
    tel = DbusTelephony("pipewire", address="AA:BB:CC:DD:EE:FF")
    modems = [
        ("/org/pipewire/Telephony/ag0", {"Address": SimpleNamespace(value="11:22:33:44:55:66")}),
        ("/org/pipewire/Telephony/ag1", {"Address": SimpleNamespace(value="AA:BB:CC:DD:EE:FF")}),
    ]

    async def fake_call(path, iface, member, sig="", body=()):
        return [modems]

    tel._call = fake_call
    assert await tel._find_gateway() == "/org/pipewire/Telephony/ag1"
    tel.address = ""
    with pytest.raises(TelephonyError, match="More than one phone"):
        await tel._find_gateway()
    modems.clear()
    with pytest.raises(TelephonyError, match="No phone connected"):
        await tel._find_gateway()


async def test_dial_rejects_malformed_numbers_and_dtmf():
    tel = DbusTelephony("pipewire")
    with pytest.raises(TelephonyError):
        await tel.dial("911; rm -rf")
    with pytest.raises(TelephonyError):
        await tel.send_tones("1234 5")


async def test_unanswered_incoming_calls_go_to_the_agent():
    phone = FakePhone()
    line = PhoneLine(BluetoothPhone(answer_incoming=True, answer_after_seconds=0.01), phone)
    answered, busy = [], [False]

    async def on_unanswered(path, number):
        answered.append((path, number))

    line.watch_incoming(on_unanswered, busy=lambda: busy[0])
    phone.emit("/c1", "incoming", "+13105550123")  # owner lets it ring
    phone.emit("/c2", "incoming", "+13105550124")
    phone.emit("/c2", "active")  # owner picks up themselves
    busy[0] = False
    await asyncio.sleep(0.05)
    assert answered == [("/c1", "+13105550123")]
    busy[0] = True
    phone.emit("/c3", "incoming", "+13105550125")
    await asyncio.sleep(0.05)
    assert len(answered) == 1  # one line: a second caller is not answered


def test_inbound_disclosures(profile):
    d = Disclosures(profile.owner, "taking a message", inbound=True)
    assert "you've reached" in d.opening() and "AI assistant" in d.opening()
    assert "not Mimi personally" in d.opening() and "recorded" in d.opening()
    assert "pass this on" in d.closing() and "AI assistant" in d.closing()


def test_auto_line_shows_the_owners_number(profile, policy, store):
    from pa_voice.policy.gate import Decision, DialRequest, PreDialGate

    auto = replace(profile, services=replace(profile.services, telephony="auto"))
    assert auto.default_caller_id == profile.owner.mobile_number
    gate = PreDialGate(policy, auto, store, clock=lambda: NOON)
    ok = gate.check(DialRequest("+12125551234", "rescheduling a dentist appointment", "business_line"))
    assert ok.decision is Decision.ALLOW
    bad = gate.check(DialRequest("+12125551234", "rescheduling a dentist appointment", "business_line",
                                 caller_id="+13105550199"))
    assert bad.decision is Decision.REFUSE and "auto line" in bad.reasons[0]


def test_every_line_must_show_a_verified_number(tmp_path, monkeypatch):
    from pa_voice.config import ROOT, load_profile

    text = (ROOT / "config/profile.example.toml").read_text()
    text = text.replace("caller_id = \"+14155550100\"        # your mobile", "caller_id = \"+13105550199\"        # your mobile")
    f = tmp_path / "p.toml"
    f.write_text(text)
    monkeypatch.setenv("PA_VOICE_ALLOW_REAL_CALLS", "1")
    with pytest.raises(ValueError, match=r"not in \[caller_id\] verified"):
        load_profile(f)


async def test_single_line_refuses_a_second_call(profile, policy, store):
    from pa_voice.dialers import LaunchDialer
    from pa_voice.policy.gate import Decision, DialRequest
    from pa_voice.service import CallService

    started = []

    async def launch(call_id):
        started.append(call_id)

    svc = CallService(profile, policy, store, LaunchDialer("bluetooth", launch), clock=lambda: NOON)
    req = DialRequest("+12125551234", "rescheduling a dentist appointment", "business_line")
    first = svc.place_call(req)
    assert first.decision is Decision.ALLOW
    second = svc.place_call(DialRequest("+12125551235", "rescheduling a dentist appointment", "business_line"))
    assert second.decision is Decision.REFUSE and "line_busy" in second.reasons[0]
    await settle()
    assert started == [first.call_id]


TELLO = """
[[lines]]
name = "tello"
kind = "bluetooth"
number = "+14155550111"
address = "11:22:33:44:55:66"

[[lines]]
name = "merge"
kind = "merge"
number = "+14155550100"
via = "sip"

[[lines]]
name = "office"
kind = "sip"
number = "+14155550100"
domain = "pbx.example.com"
user = "agent"
"""


@pytest.fixture
def multi_profile(tmp_path, monkeypatch):
    from pa_voice.config import ROOT, load_profile

    text = (ROOT / "config/profile.example.toml").read_text()
    text = text.replace('verified = ["+14155550100"]', 'verified = ["+14155550100", "+14155550111"]')
    f = tmp_path / "p.toml"
    f.write_text(text + TELLO)
    monkeypatch.setenv("PA_VOICE_ALLOW_REAL_CALLS", "1")
    return load_profile(f)


def test_lines_from_profile(multi_profile):
    names = [(ln.name, ln.kind, ln.number) for ln in multi_profile.lines]
    assert names == [
        ("phone", "bluetooth", "+14155550100"),
        ("sip", "sip", "+14155550100"),
        ("tello", "bluetooth", "+14155550111"),
        ("merge", "merge", "+14155550100"),
        ("office", "sip", "+14155550100"),
    ]
    assert multi_profile.line("office").sip.caller_id == "+14155550100"
    assert multi_profile.caller_id_for("tello") == "+14155550111"
    assert multi_profile.caller_id_for("auto") == multi_profile.owner.mobile_number


def test_gate_per_call_line(multi_profile, policy, store):
    from pa_voice.policy.gate import Decision, DialRequest, PreDialGate

    gate = PreDialGate(policy, multi_profile, store, clock=lambda: NOON)

    def req(**kw):
        return DialRequest("+12125551234", "rescheduling a dentist appointment", "business_line", **kw)

    assert gate.check(req(line="tello")).decision is Decision.ALLOW
    g = gate.check(req(line="nope"))
    assert g.decision is Decision.REFUSE and "no line named" in g.reasons[0]
    g = gate.check(req(line="tello", caller_id="+14155550100"))  # Tello SIM can't show your number
    assert g.decision is Decision.REFUSE and "tello line" in g.reasons[0]


async def test_auto_prefers_your_phone_then_sip(multi_profile, policy, store):
    from pa_voice.dialers import MockDialer
    from pa_voice.server import Lines
    from pa_voice.service import CallService

    svc = CallService(multi_profile, policy, store, MockDialer(), clock=lambda: NOON)
    lines = Lines(svc)
    ready = {"phone": True, "tello": True}
    for name, phone in lines.phones.items():
        async def available(name=name):
            return ready[name]
        phone.available = available
    mine = multi_profile.owner.mobile_number
    assert (await lines.pick("auto", mine))[0].name == "phone"
    ready["phone"] = False  # out of Bluetooth range: fall back to SIP, same number
    assert (await lines.pick("auto", mine))[0].name == "sip"
    assert (await lines.pick("tello", "+14155550111"))[0].name == "tello"
    ready["tello"] = False
    ln, why = await lines.pick("tello", "+14155550111")
    assert ln is None and "not connected" in why
    status = await lines.status()
    assert {s["name"]: s["ready"] for s in status} == {"phone": False, "sip": True, "tello": False, "merge": True,
                                                         "office": True}


async def test_merge_line_only_when_asked(multi_profile, policy, store):
    from pa_voice.dialers import MockDialer
    from pa_voice.server import Lines
    from pa_voice.service import CallService

    lines = Lines(CallService(multi_profile, policy, store, MockDialer(), clock=lambda: NOON))
    for phone in lines.phones.values():
        async def nope():
            return False
        phone.available = nope
    mine = multi_profile.owner.mobile_number
    assert (await lines.pick("auto", mine))[0].kind == "sip"  # never merge automatically
    assert (await lines.pick("merge", mine))[0].kind == "merge"


@pytest.mark.parametrize("bad,match", [
    ('[[lines]]\nname = "m"\nkind = "merge"\nnumber = "+14155550111"\nvia = "sip"\n', "your phone places"),
    ('[[lines]]\nname = "m"\nkind = "merge"\nnumber = "+14155550100"\nvia = "phone"\n', "via must name a sip"),
])
def test_merge_line_validation(tmp_path, monkeypatch, bad, match):
    from pa_voice.config import ROOT, load_profile

    text = (ROOT / "config/profile.example.toml").read_text()
    text = text.replace('verified = ["+14155550100"]', 'verified = ["+14155550100", "+14155550111"]')
    f = tmp_path / "p.toml"
    f.write_text(text + bad)
    with pytest.raises(ValueError, match=match):
        load_profile(f)


@pytest.mark.parametrize("uri,number", [
    ("sip:+13105550123@voip.ms", "+13105550123"),
    ("<sip:13105550123@1.2.3.4>", "+13105550123"),
    ("sip:anonymous@anonymous.invalid", ""),
])
def test_number_from_forwarded_call(uri, number):
    from pa_voice.server import _number_from_sip

    assert _number_from_sip(uri) == number
