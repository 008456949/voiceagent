"""Load the owner profile and the calling policy from TOML.

Both are plain data. Secrets (API keys) come from the environment, never from
these files.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = Path(os.getenv("PA_VOICE_CONFIG_DIR", ROOT / "config"))


@dataclass(frozen=True)
class VoiceProfile:
    """The single locked voice. Frozen so nothing can change it mid-call."""

    provider: str
    voice_id: str
    model: str = "eleven_flash_v2_5"
    stability: float = 0.5
    similarity_boost: float = 0.8


@dataclass(frozen=True)
class Owner:
    full_name: str
    first_name: str
    timezone: str
    mobile_number: str
    callback_number: str


@dataclass(frozen=True)
class Services:
    stt: str = "moonshine"
    llm: str = "anthropic"
    tts: str = "pocket_tts"
    llm_model: str = "claude-haiku-5-5"
    telephony: str = "mock"


@dataclass(frozen=True)
class SipAccount:
    """A SIP trunk account the bot registers with (VoIP.ms, Telnyx, ...).

    The password comes from SIP_PASS in the environment. The caller ID is
    whatever the trunk presents for this account; set it to your verified
    mobile in the trunk's portal and list it here so the gate can check it.
    """

    domain: str
    user: str
    caller_id: str
    transport: str = "udp"
    reg_interval: int = 240
    password_env: str = "SIP_PASS"  # which environment variable holds the password
    answer_incoming: bool = False  # answer calls forwarded to this account's number


@dataclass(frozen=True)
class BluetoothPhone:
    """The owner's own phone, paired with the agent's computer as a hands-free kit.

    Calls go out on the phone's own SIM and number. `address` picks the phone
    when more than one is paired. `source`/`sink` override the PipeWire call
    audio nodes if auto-detection picks the wrong ones.
    """

    address: str = ""
    backend: str = "pipewire"  # "pipewire" (PipeWire 1.4+) | "ofono"
    source: str = ""
    sink: str = ""
    answer_incoming: bool = False  # answer calls the owner doesn't pick up
    answer_after_seconds: float = 15.0


# Lines that can only present their own number (the gate enforces it).
FIXED_ID_LINES = ("sip", "bluetooth", "carrier", "auto")
LINE_KINDS = ("bluetooth", "carrier", "sip", "merge")
# "auto" tries ready lines in this order: your phone nearby, your SIM at home, a trunk.
AUTO_ORDER = {"bluetooth": 0, "carrier": 1, "sip": 2}


@dataclass(frozen=True)
class Line:
    """One way to place a call, with the number it shows.

    A Bluetooth line is a phone paired with the agent's box: your own phone, or a
    spare phone that stays next to the box with another SIM (a Tello line, say).
    A carrier line is your SIM in a card reader at home, running the carrier's
    own Wi-Fi Calling through an open-source gateway (see docs/deep-phone-bridge.md);
    the agent reaches the gateway over SIP. A SIP line is a trunk account. A
    merge line rings your phone over the SIP line named in `via`; you add the
    other party with your phone's own "Add call" and "Merge" buttons, so they
    see your number. A line always shows its own number.
    """

    name: str
    kind: str  # "bluetooth" | "carrier" | "sip" | "merge"
    number: str
    bluetooth: BluetoothPhone | None = None
    sip: SipAccount | None = None
    via: str = ""


@dataclass(frozen=True)
class Profile:
    owner: Owner
    verified_caller_ids: tuple[str, ...]
    voice: VoiceProfile
    services: Services
    sip: SipAccount | None = None
    bluetooth: BluetoothPhone | None = None
    lines: tuple[Line, ...] = ()

    def line(self, name: str) -> Line | None:
        return next((ln for ln in self.lines if ln.name == name), None)

    def caller_id_for(self, line: str | None) -> str:
        """The number a call shows: the named line's own number, else the default."""
        ln = self.line(line) if line and line != "auto" else None
        return ln.number if ln else self.default_caller_id

    @property
    def default_caller_id(self) -> str:
        t = self.services.telephony
        # Bluetooth: the phone's own SIM decides. SIP: the trunk account decides.
        if t in ("bluetooth", "auto"):
            return self.owner.mobile_number
        if t == "sip" and self.sip:
            return self.sip.caller_id
        if t == "carrier":
            ln = next((x for x in self.lines if x.kind == "carrier"), None)
            if ln:
                return ln.number
        return self.verified_caller_ids[0]


@dataclass(frozen=True)
class Policy:
    version: str
    window_start_hour: int
    window_end_hour: int
    fallback_zones: tuple[str, ...]
    max_calls_per_day: int
    max_calls_per_number_per_day: int
    default_region: str
    crisis_numbers: frozenset[str]
    premium_exchanges: frozenset[str]
    nongeographic_area_codes: frozenset[str]
    allowed_regions: frozenset[str]
    consent_bases: frozenset[str]
    solicitation_keywords: tuple[str, ...]
    max_call_minutes: int
    opening_wait_seconds: float
    record_calls: bool
    raw: dict = field(default_factory=dict, compare=False, repr=False)


def _read(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_policy(path: Path | None = None) -> Policy:
    d = _read(path or CONFIG_DIR / "policy.toml")
    w, lim, num, call = d["window"], d["limits"], d["numbers"], d["call"]
    return Policy(
        version=d["version"],
        window_start_hour=w["start_hour"],
        window_end_hour=w["end_hour"],
        fallback_zones=tuple(w["fallback_zones"]),
        max_calls_per_day=lim["max_calls_per_day"],
        max_calls_per_number_per_day=lim["max_calls_per_number_per_day"],
        default_region=num["default_region"],
        crisis_numbers=frozenset(num["crisis_numbers"]),
        premium_exchanges=frozenset(num["premium_exchanges"]),
        nongeographic_area_codes=frozenset(num["nongeographic_area_codes"]),
        allowed_regions=frozenset(num["allowed_regions"]),
        consent_bases=frozenset(d["consent"]["bases"]),
        solicitation_keywords=tuple(k.lower() for k in d["purpose"]["solicitation_keywords"]),
        max_call_minutes=call["max_call_minutes"],
        opening_wait_seconds=float(call["opening_wait_seconds"]),
        record_calls=bool(call["record_calls"]),
        raw=d,
    )


def load_profile(path: Path | None = None) -> Profile:
    if path is None:
        path = CONFIG_DIR / "profile.toml"
        if not path.exists():
            path = CONFIG_DIR / "profile.example.toml"
    d = _read(path)
    o = d["owner"]
    services = d.get("services", {})
    # Real telephony only when explicitly enabled in the environment.
    telephony = services.get("telephony", "mock")
    if os.getenv("PA_VOICE_ALLOW_REAL_CALLS") != "1":
        telephony = "mock"
    sip = SipAccount(**d["sip"]) if "sip" in d else None
    bluetooth = BluetoothPhone(**d["bluetooth"]) if "bluetooth" in d else None
    verified = tuple(d["caller_id"]["verified"])
    lines = _lines(d, o["mobile_number"], sip, bluetooth)
    for ln in lines:
        if ln.number not in verified:
            # Truth in Caller ID: every line must show a number you own and verified.
            raise ValueError(f"line {ln.name!r} shows {ln.number}, which is not in [caller_id] verified")
    return Profile(
        owner=Owner(
            full_name=o["full_name"],
            first_name=o["first_name"],
            timezone=o["timezone"],
            mobile_number=o["mobile_number"],
            callback_number=o["callback_number"],
        ),
        verified_caller_ids=verified,
        voice=VoiceProfile(**d["voice"]),
        services=Services(**{**services, "telephony": telephony}),
        sip=sip,
        bluetooth=bluetooth,
        lines=lines,
    )


def _lines(d: dict, mobile: str, sip: SipAccount | None, bluetooth: BluetoothPhone | None) -> tuple[Line, ...]:
    """[[lines]] entries, plus the [bluetooth] and [sip] sections as lines "phone" and "sip"."""
    out: list[Line] = []
    if bluetooth:
        out.append(Line("phone", "bluetooth", mobile, bluetooth=bluetooth))
    if sip:
        out.append(Line("sip", "sip", sip.caller_id, sip=sip))
    for e in d.get("lines", []):
        e = dict(e)
        name, kind, number = e.pop("name"), e.pop("kind"), e.pop("number")
        if kind not in LINE_KINDS:
            raise ValueError(f"line {name!r}: kind must be one of {LINE_KINDS}")
        if kind == "bluetooth":
            out.append(Line(name, kind, number, bluetooth=BluetoothPhone(**e)))
        elif kind == "carrier":
            # domain = the home gateway, user = the SIM's IMSI (the gateway's SIP login).
            e.setdefault("password_env", "CARRIER_SIP_PASS")
            out.append(Line(name, kind, number, sip=SipAccount(caller_id=number, **e)))
        elif kind == "merge":
            out.append(Line(name, kind, number, via=e.pop("via", "sip")))
        else:
            out.append(Line(name, kind, number, sip=SipAccount(caller_id=number, **e)))
    names = [ln.name for ln in out]
    if len(set(names)) != len(names) or "auto" in names:
        raise ValueError(f"line names must be unique and not 'auto': {names}")
    by_name = {ln.name: ln for ln in out}
    for ln in out:
        if ln.kind == "merge":
            if ln.number != mobile:
                raise ValueError(f"merge line {ln.name!r}: your phone places the call, so number must be {mobile}")
            if getattr(by_name.get(ln.via), "kind", None) != "sip":
                raise ValueError(f"merge line {ln.name!r}: via must name a sip line")
    return tuple(out)
