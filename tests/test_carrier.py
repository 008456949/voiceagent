"""Carrier line: identities, the read-only SIM probe, the gateway probe, and line wiring.

No SIM, reader, gateway or carrier is touched: the card is a fake, the gateway
is a local UDP socket.
"""

import asyncio

import pytest

from pa_voice.carrier.identity import parse_imsi
from pa_voice.carrier.probe import gateway_alive, options_request, status_code
from pa_voice.carrier.sim import (
    SimError,
    SimProbe,
    decode_imsi,
    parse_ef_dir_record,
    swap_nibbles,
)
from tests.conftest import NOON

IMSI = "310260123456789"  # T-Mobile US network (Tello SIMs use it), made-up subscriber


# ---- identities (3GPP TS 23.003) --------------------------------------------------

def test_identity_from_us_imsi():
    ident = parse_imsi(IMSI)
    assert (ident.mcc, ident.mnc) == ("310", "260")
    assert ident.epdg_fqdn == "epdg.epc.mnc260.mcc310.pub.3gppnetwork.org"
    assert ident.impi == f"{IMSI}@ims.mnc260.mcc310.3gppnetwork.org"
    assert ident.temp_impu == f"sip:{IMSI}@ims.mnc260.mcc310.3gppnetwork.org"
    assert ident.eap_aka_nai == f"0{IMSI}@nai.epc.mnc260.mcc310.3gppnetwork.org"


def test_two_digit_mnc_is_zero_padded():
    ident = parse_imsi("234150123456789")  # Vodafone UK
    assert ident.mnc == "015"
    assert ident.epdg_fqdn == "epdg.epc.mnc015.mcc234.pub.3gppnetwork.org"
    assert parse_imsi("234150123456789", mnc_len=3).mnc == "150"


@pytest.mark.parametrize("bad", ["", "12345", "31026012345678x", "3102601234567890"])
def test_bad_imsi(bad):
    with pytest.raises(ValueError):
        parse_imsi(bad)


# ---- SIM probe against a fake card ---------------------------------------------------

USIM_AID = bytes.fromhex("A0000000871002FFFFFFFF8907090000")
ISIM_AID = bytes.fromhex("A0000000871004FFFFFFFF8907090000")


def ef_imsi(imsi: str) -> bytes:
    digits = "9" + imsi  # parity nibble for an odd-length IMSI
    body = bytes((int(digits[i + 1]) << 4) | int(digits[i]) for i in range(0, len(digits), 2))
    return bytes([len(body)]) + body


def dir_record(aid: bytes) -> bytes:
    inner = bytes([0x4F, len(aid)]) + aid + bytes([0x50, 0x04]) + b"USIM"
    return bytes([0x61, len(inner)]) + inner + b"\xff" * 4


class FakeCard:
    """A UICC with EF_ICCID, EF_DIR (USIM + ISIM), and in the USIM EF_IMSI and EF_AD."""

    def __init__(self, apps=(USIM_AID, ISIM_AID)):
        self.files = {
            0x2FE2: bytes.fromhex("98101032547698103254"),  # ICCID 89010123456789012345 (swapped BCD)
            0x6F07: ef_imsi(IMSI),
            0x6FAD: bytes([0x00, 0x00, 0x00, 0x03]),
        }
        self.records = [dir_record(a) for a in apps]
        self.selected = None
        self.sent: list[bytes] = []

    def __call__(self, apdu: bytes):
        self.sent.append(apdu)
        ins = apdu[1]
        if ins == 0xA4:
            if apdu[2] == 0x04:
                aid = apdu[5:]
                ok = any(r[4:4 + len(aid)] == aid for r in self.records)
                return b"", *((0x90, 0x00) if ok else (0x6A, 0x82))
            fid = int.from_bytes(apdu[5:7], "big")
            if fid == 0x3F00 or fid == 0x2F00 or fid in self.files:
                self.selected = fid
                return b"", 0x90, 0x00
            return b"", 0x6A, 0x82
        if ins == 0xB0:
            return self.files[self.selected][: apdu[4]], 0x90, 0x00
        if ins == 0xB2:
            n = apdu[2]
            if self.selected != 0x2F00 or n > len(self.records):
                return b"", 0x6A, 0x83
            rec = self.records[n - 1]
            if apdu[4] != len(rec):
                return b"", 0x6C, len(rec)  # tell the reader the right length
            return rec, 0x90, 0x00
        return b"", 0x6D, 0x00


def test_probe_reads_imsi_iccid_and_apps():
    card = FakeCard()
    info = SimProbe(card).read()
    assert info.imsi == IMSI
    assert info.iccid == "89010123456789012345"
    assert info.apps == ["USIM", "ISIM"] and info.has_isim
    assert info.mnc_len == 3
    # Read-only: only SELECT, READ BINARY, READ RECORD ever reached the card.
    assert {a[1] for a in card.sent} <= {0xA4, 0xB0, 0xB2, 0xC0}


def test_probe_without_usim_fails_clearly():
    with pytest.raises(SimError, match="no USIM"):
        SimProbe(FakeCard(apps=(ISIM_AID,))).read()


def test_probe_refuses_to_authenticate():
    probe = SimProbe(FakeCard())
    with pytest.raises(SimError, match="non-read"):
        probe._send(bytes.fromhex("008800812210") + b"\x00" * 34)  # AUTHENTICATE


def test_encoding_helpers():
    assert swap_nibbles(bytes.fromhex("98F1")) == "891"
    assert decode_imsi(ef_imsi(IMSI)) == IMSI
    assert parse_ef_dir_record(b"\xff" * 20) is None
    with pytest.raises(SimError):
        decode_imsi(b"\xff" * 9)


# ---- gateway probe -------------------------------------------------------------------

def test_options_request_is_well_formed():
    msg = options_request("10.0.0.2", 5060, "10.0.0.9", 40000).decode()
    assert msg.startswith("OPTIONS sip:10.0.0.2:5060 SIP/2.0\r\n")
    assert "CSeq: 1 OPTIONS" in msg and msg.endswith("\r\n\r\n")
    assert status_code(b"SIP/2.0 200 OK\r\nVia: x\r\n\r\n") == 200
    assert status_code(b"garbage") is None


class _FakeGateway(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.t = transport

    def datagram_received(self, data, addr):
        assert data.startswith(b"OPTIONS ")
        self.t.sendto(b"SIP/2.0 200 OK\r\nContent-Length: 0\r\n\r\n", addr)


async def test_gateway_alive_against_a_local_fake():
    loop = asyncio.get_running_loop()
    tr, _ = await loop.create_datagram_endpoint(_FakeGateway, local_addr=("127.0.0.1", 0))
    port = tr.get_extra_info("sockname")[1]
    try:
        assert await gateway_alive("127.0.0.1", port, timeout=1)
    finally:
        tr.close()
    assert not await gateway_alive("127.0.0.1", port, timeout=0.2)  # nothing listening now


# ---- the carrier line in the profile, the gate and "auto" -------------------------------

CARRIER = """
[[lines]]
name = "carrier"
kind = "carrier"
number = "+14155550100"      # the SIM's own number (here: the owner's mobile)
domain = "127.0.0.1:5060"    # the home gateway
user = "310260123456789"     # the gateway's SIP login is the SIM's IMSI
"""


@pytest.fixture
def carrier_profile(tmp_path, monkeypatch):
    from pa_voice.config import ROOT, load_profile

    monkeypatch.setenv("PA_VOICE_ALLOW_REAL_CALLS", "1")
    f = tmp_path / "p.toml"
    f.write_text((ROOT / "config/profile.example.toml").read_text() + CARRIER)
    return load_profile(f)


def test_carrier_line_from_profile(carrier_profile):
    ln = carrier_profile.line("carrier")
    assert ln.kind == "carrier" and ln.number == "+14155550100"
    assert ln.sip.domain == "127.0.0.1:5060" and ln.sip.user == IMSI
    assert ln.sip.password_env == "CARRIER_SIP_PASS"  # separate from the trunk's SIP_PASS


def test_carrier_line_must_show_a_verified_number(tmp_path, monkeypatch):
    from pa_voice.config import ROOT, load_profile

    f = tmp_path / "p.toml"
    f.write_text((ROOT / "config/profile.example.toml").read_text()
                 + CARRIER.replace("+14155550100", "+14155550199"))
    with pytest.raises(ValueError, match="not in \\[caller_id\\] verified"):
        load_profile(f)


def test_gate_refuses_spoofing_on_the_carrier_line(carrier_profile, policy, store):
    from pa_voice.policy.gate import Decision, DialRequest, PreDialGate

    gate = PreDialGate(policy, carrier_profile, store, clock=lambda: NOON)
    ok = gate.check(DialRequest("+12125551234", "rescheduling a dentist appointment", "business_line",
                                line="carrier"))
    assert ok.decision is Decision.ALLOW
    bad = gate.check(DialRequest("+12125551234", "rescheduling a dentist appointment", "business_line",
                                 line="carrier", caller_id="+12125550000"))
    assert bad.decision is Decision.REFUSE
    # Emergency numbers are refused before any line is touched.
    sos = gate.check(DialRequest("911", "test", "business_line", line="carrier"))
    assert sos.decision is Decision.REFUSE


async def test_auto_order_phone_then_carrier_then_trunk(carrier_profile, policy, store):
    from pa_voice.dialers import MockDialer
    from pa_voice.server import Lines
    from pa_voice.service import CallService

    svc = CallService(carrier_profile, policy, store, MockDialer(), clock=lambda: NOON)
    lines = Lines(svc)
    phone_up, gateway_up = {"v": True}, {"v": True}

    async def available():
        return phone_up["v"]

    async def alive(domain):
        return gateway_up["v"]

    lines.phones["phone"].available = available
    lines.gateway_alive = alive
    mine = carrier_profile.owner.mobile_number
    assert (await lines.pick("auto", mine))[0].name == "phone"
    phone_up["v"] = False
    assert (await lines.pick("auto", mine))[0].name == "carrier"
    gateway_up["v"] = False
    assert (await lines.pick("auto", mine))[0].name == "sip"
    ln, why = await lines.pick("carrier", mine)
    assert ln is None and "home gateway did not answer" in why


def test_carrier_dialer_is_single_line(monkeypatch):
    from pa_voice.dialers import make_dialer

    monkeypatch.setenv("PA_VOICE_ALLOW_REAL_CALLS", "1")

    async def launch(cid):
        return None

    d = make_dialer("carrier", launch)
    assert d.name == "carrier" and d.single_line
