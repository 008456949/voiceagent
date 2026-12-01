"""Number normalization and classification, built on Google's libphonenumber.

libphonenumber supplies E.164 parsing, number types (premium, toll-free,
personal), emergency short codes and time zones. This module only adds the
classes our policy cares about.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import phonenumbers
from phonenumbers import PhoneNumberType, shortnumberinfo
from phonenumbers import timezone as pn_timezone

from pa_voice.config import Policy


class NumberClass(StrEnum):
    OK = "ok"
    EMERGENCY = "emergency"  # hard
    CRISIS = "crisis"  # hard
    SHORT_CODE = "short_code"  # hard (N11 and other short numbers)
    PREMIUM = "premium"  # hard
    INVALID = "invalid"  # hard
    INTERNATIONAL = "international"  # soft
    NONGEOGRAPHIC = "nongeographic"  # soft


HARD_CLASSES = {
    NumberClass.EMERGENCY,
    NumberClass.CRISIS,
    NumberClass.SHORT_CODE,
    NumberClass.PREMIUM,
    NumberClass.INVALID,
}


@dataclass(frozen=True)
class NumberInfo:
    raw: str
    e164: str | None
    region: str | None
    number_class: NumberClass
    time_zones: tuple[str, ...]
    detail: str = ""


def _digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def classify(raw: str, policy: Policy) -> NumberInfo:
    region = policy.default_region
    digits = _digits(raw)

    # Short numbers first: 911, 988, 112, N11. libphonenumber knows them.
    if 0 < len(digits) <= 6 and not raw.strip().startswith("+"):
        try:
            sn = phonenumbers.parse(digits, region)
        except phonenumbers.NumberParseException:
            sn = None
        if sn is not None and shortnumberinfo.is_emergency_number(digits, region):
            return NumberInfo(raw, None, region, NumberClass.EMERGENCY, (), "emergency short code")
        if digits == "988":
            return NumberInfo(raw, None, region, NumberClass.CRISIS, (), "988 crisis line")
        return NumberInfo(raw, None, region, NumberClass.SHORT_CODE, (), "short code")

    try:
        pn = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException as e:
        return NumberInfo(raw, None, None, NumberClass.INVALID, (), f"unparseable: {e}")

    e164 = phonenumbers.format_number(pn, phonenumbers.PhoneNumberFormat.E164)
    num_region = phonenumbers.region_code_for_number(pn)
    zones = tuple(z for z in pn_timezone.time_zones_for_number(pn) if z != "Etc/Unknown")
    nsn = phonenumbers.national_significant_number(pn)

    def info(cls: NumberClass, detail: str = "") -> NumberInfo:
        return NumberInfo(raw, e164, num_region, cls, zones, detail)

    # Emergency numbers written in long form, e.g. "+1 911".
    if shortnumberinfo.is_emergency_number(nsn, region):
        return info(NumberClass.EMERGENCY, "emergency number")
    if e164 in policy.crisis_numbers:
        return info(NumberClass.CRISIS, "crisis or helpline")

    ntype = phonenumbers.number_type(pn)
    if pn.country_code == 1 and len(nsn) == 10:
        npa, nxx = nsn[:3], nsn[3:6]
        if npa == "900" or nxx in policy.premium_exchanges:
            return info(NumberClass.PREMIUM, f"pay-per-call ({npa}-{nxx})")
        if npa in policy.nongeographic_area_codes:
            return info(NumberClass.NONGEOGRAPHIC, f"non-geographic area code {npa}")
    if ntype in (PhoneNumberType.PREMIUM_RATE, PhoneNumberType.SHARED_COST):
        return info(NumberClass.PREMIUM, "premium-rate number")
    if not phonenumbers.is_valid_number(pn):
        return info(NumberClass.INVALID, "not a valid number")
    if num_region not in policy.allowed_regions:
        return info(NumberClass.INTERNATIONAL, f"region {num_region}")
    if ntype in (PhoneNumberType.PERSONAL_NUMBER, PhoneNumberType.UAN, PhoneNumberType.PAGER):
        return info(NumberClass.NONGEOGRAPHIC, f"number type {ntype}")
    return info(NumberClass.OK)
