import os
from datetime import UTC, datetime

import pytest

os.environ.setdefault("PA_VOICE_NO_APP", "1")
os.environ.pop("PA_VOICE_ALLOW_REAL_CALLS", None)

from pa_voice.config import load_policy, load_profile  # noqa: E402
from pa_voice.dialers import MockDialer  # noqa: E402
from pa_voice.safety.disclosure import Disclosures  # noqa: E402
from pa_voice.service import CallService  # noqa: E402
from pa_voice.store import Store  # noqa: E402

# 2026-12-01 18:00 UTC = 1 PM Eastern, 10 AM Pacific, 8 AM Hawaii: open everywhere.
NOON = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
# 2026-12-02 04:00 UTC = 11 PM Eastern, 8 PM Pacific.
LATE = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)


@pytest.fixture
def policy():
    return load_policy()


@pytest.fixture
def profile():
    return load_profile()


@pytest.fixture
def store():
    return Store(":memory:")


@pytest.fixture
def service(profile, policy, store):
    return CallService(profile, policy, store, MockDialer(), clock=lambda: NOON)


@pytest.fixture
def disclosures(profile):
    return Disclosures(profile.owner, "rescheduling a dentist appointment")
