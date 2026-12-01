"""Control plane: the one place that decides whether a call happens.

REST, the CLI and (stage 4) the MCP server are thin skins over `CallService`,
so every caller gets the same guardrails.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from pa_voice.config import Policy, Profile
from pa_voice.dialers import Dialer
from pa_voice.pipeline.bot import Brief
from pa_voice.policy.gate import Decision, DialRequest, GateResult, OwnerApproval, PreDialGate
from pa_voice.safety.sensitive import redact
from pa_voice.store import Store, new_call_id, utcnow


@dataclass
class PlacedCall:
    call_id: str
    decision: Decision
    reasons: list[str]
    gate: GateResult
    approval_id: str | None = None
    provider_call_id: str | None = None


@dataclass
class ActiveCall:
    call_id: str
    request: DialRequest
    brief: Brief
    e164: str
    caller_id: str


@dataclass
class CallService:
    profile: Profile
    policy: Policy
    store: Store
    dialer: Dialer
    secrets: tuple[str, ...] = ()
    clock: object = utcnow
    active: dict[str, ActiveCall] = field(default_factory=dict)
    pending: dict[str, tuple[str, DialRequest, Brief]] = field(default_factory=dict)
    line: object = None  # the owner's phone over Bluetooth, when inbound answering is on

    @property
    def gate(self) -> PreDialGate:
        return PreDialGate(self.policy, self.profile, self.store, clock=self.clock)

    def place_call(self, req: DialRequest, brief: Brief | None = None) -> PlacedCall:
        brief = brief or Brief(purpose=req.purpose)
        call_id = new_call_id()
        self.store.log(
            call_id,
            "request",
            to=req.to,
            purpose=redact(req.purpose, self.secrets),
            consent_basis=req.consent_basis,
            direction="outbound",
            requested_by=req.requested_by,
            expected_call=req.expected_call,
            line=req.line or "default",
        )
        return self._gate_and_dial(call_id, req, brief, approval=None)

    def approve(self, approval_id: str, approved_by: str, reason: str = "") -> PlacedCall:
        """Owner-only: clear the soft checks for one pending call, then re-check."""
        call_id, req, brief = self.pending.pop(approval_id)
        approval = OwnerApproval(
            approved_by=approved_by,
            reason=reason,
            covers=("blocked_class", "consent", "window"),
            expires_at=self.clock() + timedelta(minutes=15),
        )
        self.store.log(call_id, "owner_approval", approved_by=approved_by, reason=reason)
        return self._gate_and_dial(call_id, req, brief, approval)

    def _gate_and_dial(self, call_id, req, brief, approval) -> PlacedCall:
        g = self.gate.check(req, approval)
        self.store.log(call_id, "gate", **g.to_log())
        placed = PlacedCall(call_id, g.decision, g.reasons, g)
        if g.decision is Decision.NEEDS_APPROVAL:
            approval_id = "appr_" + uuid.uuid4().hex[:12]
            self.pending[approval_id] = (call_id, req, brief)
            placed.approval_id = approval_id
            return placed
        if g.decision is Decision.REFUSE:
            self.store.log(call_id, "outcome", outcome="refused_by_gate")
            return placed
        if getattr(self.dialer, "single_line", False) and self.active:
            # One phone, one call: the agent never puts a live call on hold to dial.
            placed.decision = Decision.REFUSE
            placed.reasons = ["line_busy: the agent is already on a call"]
            self.store.log(call_id, "outcome", outcome="line_busy")
            return placed
        caller_id = req.caller_id or self.profile.caller_id_for(req.line)
        self.active[call_id] = ActiveCall(call_id, req, brief, g.e164, caller_id)
        res = self.dialer.dial(g.e164, caller_id, call_id, record=self.policy.record_calls)
        self.store.log(call_id, "dialed", provider=res.provider, provider_call_id=res.provider_call_id, caller_id=caller_id)
        placed.provider_call_id = res.provider_call_id
        return placed
