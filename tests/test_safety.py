import pytest

from pa_voice.safety import disclosure as d
from pa_voice.safety import sensitive as s


def test_opening_disclosure_has_required_parts(disclosures, profile):
    t = disclosures.opening()
    assert "AI assistant" in t and profile.owner.full_name in t
    assert f"not {profile.owner.first_name}" in t
    assert "recorded" in t and "dentist" in t


def test_closing_has_identity_and_callback(disclosures, profile):
    t = disclosures.closing()
    assert "AI assistant" in t and profile.owner.full_name in t
    assert "415, 555, 0 1 0 0" in t


@pytest.mark.parametrize("q", [
    "Wait, are you a real person?", "Am I talking to a robot?", "is this a recording",
    "Is this Mimi?", "am I speaking with Mimi Example", "Are you human?", "who am I speaking with",
])
def test_identity_questions_detected(profile, q):
    assert d.asks_identity(q, profile.owner)


@pytest.mark.parametrize("q", ["Sure, what time works?", "We have Tuesday at 3", "Is this about the appointment?"])
def test_identity_not_overtriggered(profile, q):
    assert not d.asks_identity(q, profile.owner)


@pytest.mark.parametrize("q", [
    "Please don't call this number again", "Take me off your list", "stop calling me",
    "Put us on your do not call list", "never call here again",
])
def test_dnc_detected(q):
    assert d.requests_dnc(q)


@pytest.mark.parametrize("q", ["Don't worry, I'll call you back", "Can you call me tomorrow?", "Stop by anytime"])
def test_dnc_not_overtriggered(q):
    assert not d.requests_dnc(q)


@pytest.mark.parametrize("text", [
    "Yes, this is Mimi.", "I'm Mimi Example.", "I am a real person.", "I'm not an AI.", "Yes, I'm human.",
])
def test_claims_blocked(profile, text):
    assert d.claims_to_be_human_or_owner(text, profile.owner)


@pytest.mark.parametrize("text", [
    "I'm calling for Mimi.", "This is Mimi's assistant.", "I'm an AI assistant for Mimi Example.",
    "Tuesday at three works.",
])
def test_claims_not_overtriggered(profile, text):
    assert not d.claims_to_be_human_or_owner(text, profile.owner)


@pytest.mark.parametrize("text", [
    "The card number is 4111 1111 1111 1111.",
    "It's 4111-1111-1111-1111",
    "four one one one one one one one one one one one one one one one",
    "My SSN is 123-45-6789",
    "The PIN is 4821",
    "password: hunter2",
    "Sure, the verification code is 991203",
])
def test_output_blocks_sensitive(text):
    assert not s.check_output(text).allowed


@pytest.mark.parametrize("text", [
    "Tuesday at 3 PM works.", "My order number is 55512.", "The ZIP code is 94110.",
    "Mimi can be reached at 415, 555, 0 1 0 0.", "That would be $1,250 total.",
])
def test_output_allows_normal_speech(text):
    assert s.check_output(text).allowed


def test_output_blocks_marked_secret():
    assert not s.check_output("my account is 9 8 7 6 5 4", secrets=("987654",)).allowed


def test_redact():
    r = s.redact("card 4111 1111 1111 1111, ssn 123-45-6789, pin: 4821")
    assert "4111" not in r and "6789" not in r and "4821" not in r


def test_dtmf():
    assert s.check_dtmf("1").allowed and s.check_dtmf("#").allowed and s.check_dtmf("2#").allowed
    assert not s.check_dtmf("4111111111111111").allowed
    assert not s.check_dtmf("4821#").allowed  # unmarked 4-digit string: could be a PIN
    assert s.check_dtmf("94110#", safe_values=("94110",)).allowed


@pytest.mark.parametrize("q", [
    "Can I get the card number?", "What's your PIN?", "Please read me the code we just texted",
    "I need the last four of your social", "What's the password on the account?",
])
def test_asks_for_sensitive(q):
    assert s.asks_for_sensitive(q)
