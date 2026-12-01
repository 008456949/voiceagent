"""The pre-dial policy gate.

Code, not prompt: the LLM or an API caller can ask to dial, but only
`PreDialGate.check` can approve it. Checks run in the order of the safety spec;
the first hard failure stops the dial. Soft failures (international number,
closed window for an expected call, missing consent basis) return
NEEDS_APPROVAL, which only the owner can clear, one call at a time.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from pa_voice.config import FIXED_ID_LINES, Policy, Profile
from pa_voice.policy.numbers import HARD_CLASSES, NumberClass, classify
from pa_voice.store import Store, utcnow


class Decision(StrEnum):
    ALLOW = "allow"
    REFUSE = "refuse"
    NEEDS_APPROVAL = "needs_approval"


@dataclass
class DialRequest:
    to: str
    purpose: str
    consent_basis: str | None = None
    caller_id: str | None = None  # defaults to the owner's verified mobile
    recipient_timezone: str | None = None  # from the contact or business record
    expected_call: bool = False  # recipient asked for a call at this time
    requested_by: str = "api"
    line: str | None = None  # a named line from the profile, or "auto"


@dataclass
class OwnerApproval:
    """Per-call approval from the owner. Never standing, never from an agent."""

    approved_by: str
    reason: str
    covers: tuple[str, ...]  # which soft checks it clears, e.g. ("window",)
    expires_at: datetime


@dataclass
class CheckResult:
    name: str
    passed: bool
    hard: bool = True
    detail: str = ""


@dataclass
class GateResult:
    decision: Decision
    checks: list[CheckResult] = field(default_factory=list)
    e164: str | None = None
    time_zones: tuple[str, ...] = ()
    policy_version: str = ""

    @property
    def reasons(self) -> list[str]:
        return [f"{c.name}: {c.detail}" for c in self.checks if not c.passed]

    def to_log(self) -> dict:
        return {
            "decision": self.decision.value,
            "e164": self.e164,
            "time_zones": list(self.time_zones),
            "policy_version": self.policy_version,
            "checks": [asdict(c) for c in self.checks],
        }


class PreDialGate:
    def __init__(self, policy: Policy, profile: Profile, store: Store, clock=utcnow):
        self.policy = policy
        self.profile = profile
        self.store = store
        self.clock = clock

    def check(self, req: DialRequest, approval: OwnerApproval | None = None) -> GateResult:
        p = self.policy
        now = self.clock()
        checks: list[CheckResult] = []
        soft_failures: list[str] = []
        covered = set()
        if approval and approval.expires_at > now:
            covered = set(approval.covers)

        def result(decision: Decision, info=None) -> GateResult:
            return GateResult(
                decision,
                checks,
                getattr(info, "e164", None),
                getattr(info, "time_zones", ()),
                p.version,
            )

        def soft(name: str, detail: str) -> None:
            ok = name in covered
            checks.append(CheckResult(name, ok, hard=False, detail=detail + (" (owner approved)" if ok else "")))
            if not ok:
                soft_failures.append(name)

        # 1. Normalize
        info = classify(req.to, p)
        if info.e164 is None or info.number_class is NumberClass.INVALID:
            checks.append(CheckResult("normalize", False, detail=info.detail or "invalid number"))
            if info.number_class in HARD_CLASSES - {NumberClass.INVALID}:
                checks.append(CheckResult("blocked_class", False, detail=f"{info.number_class}: {info.detail}"))
            return result(Decision.REFUSE, info)
        checks.append(CheckResult("normalize", True, detail=info.e164))

        # 2. Blocked number classes
        if info.number_class in HARD_CLASSES:
            checks.append(CheckResult("blocked_class", False, detail=f"{info.number_class}: {info.detail}"))
            return result(Decision.REFUSE, info)
        if info.number_class in (NumberClass.INTERNATIONAL, NumberClass.NONGEOGRAPHIC):
            soft("blocked_class", f"{info.number_class}: {info.detail}")
        else:
            checks.append(CheckResult("blocked_class", True))

        # 3. Internal do-not-call list (hard, no override)
        if self.store.is_dnc(info.e164):
            checks.append(CheckResult("dnc", False, detail="number is on the do-not-call list"))
            return result(Decision.REFUSE, info)
        checks.append(CheckResult("dnc", True))

        # 4. Consent basis
        if req.consent_basis in p.consent_bases:
            checks.append(CheckResult("consent", True, hard=False, detail=req.consent_basis))
        else:
            soft("consent", f"no valid consent basis (got {req.consent_basis!r})")

        # 5. Calling window in the recipient's local time (strictest-of)
        zones = (req.recipient_timezone,) if req.recipient_timezone else info.time_zones
        if not zones or len(zones) > len(p.fallback_zones):
            zones = p.fallback_zones  # number maps to "anywhere": use every US zone
        closed = [z for z in zones if not self._window_open(now, z)]
        if not closed:
            checks.append(CheckResult("window", True, hard=False, detail=",".join(zones)))
        elif req.expected_call:
            soft("window", f"outside 8 AM-9 PM in {', '.join(closed)}; expected call needs owner approval")
        else:
            checks.append(CheckResult("window", False, detail=f"outside 8 AM-9 PM in {', '.join(closed)}"))
            return result(Decision.REFUSE, info)

        # 6. Caller ID and purpose
        if req.line and req.line != "auto" and self.profile.line(req.line) is None:
            checks.append(CheckResult("caller_id", False, detail=f"no line named {req.line!r}"))
            return result(Decision.REFUSE, info)
        shown = self.profile.caller_id_for(req.line)
        caller_id = req.caller_id or shown
        line = req.line if req.line and req.line != "auto" else self.profile.services.telephony
        if caller_id != shown and (line in FIXED_ID_LINES or self.profile.line(line)):
            checks.append(CheckResult("caller_id", False, detail=f"the {line} line can only present its own number"))
            return result(Decision.REFUSE, info)
        if caller_id not in self.profile.verified_caller_ids:
            checks.append(CheckResult("caller_id", False, detail=f"{caller_id} is not a verified number you own"))
            return result(Decision.REFUSE, info)
        checks.append(CheckResult("caller_id", True, detail=caller_id))
        purpose = (req.purpose or "").strip()
        if len(purpose) < 5:
            checks.append(CheckResult("purpose", False, detail="purpose is required"))
            return result(Decision.REFUSE, info)
        hits = [k for k in p.solicitation_keywords if k in purpose.lower()]
        if hits:
            checks.append(CheckResult("purpose", False, detail=f"looks like solicitation ({', '.join(hits)})"))
            return result(Decision.REFUSE, info)
        checks.append(CheckResult("purpose", True))

        # 7. Rate limits (architecture doc)
        day_ago = now - timedelta(days=1)
        if self.store.dials_since(day_ago) >= p.max_calls_per_day:
            checks.append(CheckResult("rate_limit", False, detail="daily call limit reached"))
            return result(Decision.REFUSE, info)
        if self.store.dials_since(day_ago, info.e164) >= p.max_calls_per_number_per_day:
            checks.append(CheckResult("rate_limit", False, detail="per-number daily limit reached"))
            return result(Decision.REFUSE, info)
        checks.append(CheckResult("rate_limit", True))

        if soft_failures:
            return result(Decision.NEEDS_APPROVAL, info)
        return result(Decision.ALLOW, info)

    def _window_open(self, now: datetime, zone: str) -> bool:
        local = now.astimezone(ZoneInfo(zone))
        return self.policy.window_start_hour <= local.hour < self.policy.window_end_hour
