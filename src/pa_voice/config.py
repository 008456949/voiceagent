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


@dataclass(frozen=True)
class Profile:
    owner: Owner
    verified_caller_ids: tuple[str, ...]
    voice: VoiceProfile
    services: Services
    sip: SipAccount | None = None

    @property
    def default_caller_id(self) -> str:
        # Over SIP the trunk account decides the caller ID, so that's the one we use.
        if self.services.telephony == "sip" and self.sip:
            return self.sip.caller_id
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
    return Profile(
        owner=Owner(
            full_name=o["full_name"],
            first_name=o["first_name"],
            timezone=o["timezone"],
            mobile_number=o["mobile_number"],
            callback_number=o["callback_number"],
        ),
        verified_caller_ids=tuple(d["caller_id"]["verified"]),
        voice=VoiceProfile(**d["voice"]),
        services=Services(**{**services, "telephony": telephony}),
        sip=sip,
    )
