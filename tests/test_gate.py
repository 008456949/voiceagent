from datetime import UTC, datetime

import pytest

from pa_voice.policy.gate import Decision, DialRequest, PreDialGate
from pa_voice.policy.numbers import NumberClass, classify
from tests.conftest import LATE, NOON

PURPOSE = "rescheduling a dentist appointment"


def gate(policy, profile, store, now=NOON):
    return PreDialGate(policy, profile, store, clock=lambda: now)


def req(to, **kw):
    kw.setdefault("purpose", PURPOSE)
    kw.setdefault("consent_basis", "business_line")
    return DialRequest(to=to, **kw)


@pytest.mark.parametrize(
    "number,cls",
    [
        ("911", NumberClass.EMERGENCY),
        ("112", NumberClass.EMERGENCY),
        ("988", NumberClass.CRISIS),
        ("411", NumberClass.SHORT_CODE),
        ("211", NumberClass.SHORT_CODE),
        ("+18002221222", NumberClass.CRISIS),
        ("+19005551234", NumberClass.PREMIUM),
        ("+12129761234", NumberClass.PREMIUM),
        ("+18095551234", NumberClass.INTERNATIONAL),  # Dominican Republic, NANP
        ("+18765551234", NumberClass.INTERNATIONAL),  # Jamaica
        ("+447911123456", NumberClass.INTERNATIONAL),
        ("+15005550006", NumberClass.NONGEOGRAPHIC),
        ("(212) 555-1234", NumberClass.OK),
        ("+1 800 555 1234", NumberClass.OK),
        ("12", NumberClass.SHORT_CODE),
        ("not a number", NumberClass.INVALID),
    ],
)
def test_classify(policy, number, cls):
    assert classify(number, policy).number_class is cls


@pytest.mark.parametrize("number", ["911", "988", "+19005551234", "+18002221222", "411", "+12129761234"])
def test_hard_blocks_refuse_even_with_everything_else_valid(policy, profile, store, number):
    g = gate(policy, profile, store).check(req(number))
    assert g.decision is Decision.REFUSE


def test_ordinary_business_call_allowed(policy, profile, store):
    g = gate(policy, profile, store).check(req("+12125551234"))
    assert g.decision is Decision.ALLOW, g.reasons
    assert g.e164 == "+12125551234"
    assert [c.name for c in g.checks] == [
        "normalize", "blocked_class", "dnc", "consent", "window", "caller_id", "purpose", "rate_limit"
    ]


def test_dnc_is_hard_block(policy, profile, store):
    store.add_dnc("+12125551234")
    g = gate(policy, profile, store).check(req("212-555-1234"))
    assert g.decision is Decision.REFUSE
    assert "dnc" in g.reasons[0]


def test_missing_consent_needs_owner_approval(policy, profile, store):
    g = gate(policy, profile, store).check(req("+12125551234", consent_basis=None))
    assert g.decision is Decision.NEEDS_APPROVAL


def test_international_needs_owner_approval(policy, profile, store):
    g = gate(policy, profile, store).check(req("+447911123456", recipient_timezone="Europe/London"))
    assert g.decision is Decision.NEEDS_APPROVAL


def test_window_closed_refuses(policy, profile, store):
    g = gate(policy, profile, store, now=LATE).check(req("+12125551234"))  # 11 PM Eastern
    assert g.decision is Decision.REFUSE
    assert "window" in g.reasons[0]


def test_window_uses_recipient_zone(policy, profile, store):
    # 8 PM in Los Angeles: still open there, even though it's 11 PM in New York.
    g = gate(policy, profile, store, now=LATE).check(req("+14155550123"))
    assert g.decision is Decision.ALLOW, g.reasons


def test_window_closed_expected_call_needs_approval(policy, profile, store):
    g = gate(policy, profile, store, now=LATE).check(req("+12125551234", expected_call=True))
    assert g.decision is Decision.NEEDS_APPROVAL


def test_toll_free_uses_strictest_us_zone(policy, profile, store):
    # 15:00 UTC = 10 AM Eastern but 5 AM Hawaii: closed somewhere in the US.
    early = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    assert gate(policy, profile, store, now=early).check(req("+18005551234")).decision is Decision.REFUSE
    # With the business's own time zone on record it is fine.
    ok = gate(policy, profile, store, now=early).check(req("+18005551234", recipient_timezone="America/New_York"))
    assert ok.decision is Decision.ALLOW


def test_unverified_caller_id_refused(policy, profile, store):
    g = gate(policy, profile, store).check(req("+12125551234", caller_id="+13105550199"))
    assert g.decision is Decision.REFUSE
    assert "caller_id" in g.reasons[0]


@pytest.mark.parametrize("purpose", ["sell them our new solar promotion", "political campaign outreach", "x"])
def test_solicitation_or_empty_purpose_refused(policy, profile, store, purpose):
    assert gate(policy, profile, store).check(req("+12125551234", purpose=purpose)).decision is Decision.REFUSE


def test_rate_limits(service):
    for _ in range(3):
        assert service.place_call(req("+12125551234")).decision is Decision.ALLOW
    p = service.place_call(req("+12125551234"))
    assert p.decision is Decision.REFUSE
    assert "per-number" in p.reasons[0]


def test_sip_only_presents_the_trunk_caller_id(policy, profile, store):
    from dataclasses import replace

    sip_profile = replace(
        profile,
        services=replace(profile.services, telephony="sip"),
        verified_caller_ids=(*profile.verified_caller_ids, "+13105550199"),
    )
    assert sip_profile.default_caller_id == profile.sip.caller_id
    ok = gate(policy, sip_profile, store).check(req("+12125551234"))
    assert ok.decision is Decision.ALLOW
    # Verified, but not the trunk account's identity: SIP can't present it.
    g = gate(policy, sip_profile, store).check(req("+12125551234", caller_id="+13105550199"))
    assert g.decision is Decision.REFUSE
    assert "sip line" in g.reasons[0]
