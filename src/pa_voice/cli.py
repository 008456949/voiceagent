"""Command line: check a number against the gate, or place a (mock) call.

    pa-voice check +12125551234 --purpose "reschedule my dentist appointment" --consent business_line
    pa-voice call  +12125551234 --purpose "..." --consent business_line   # mock unless real calls enabled
    pa-voice log   <call_id>
"""

from __future__ import annotations

import argparse
import json
import os

from pa_voice.config import load_policy, load_profile
from pa_voice.dialers import make_dialer
from pa_voice.policy.gate import DialRequest, PreDialGate
from pa_voice.service import CallService
from pa_voice.store import Store


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pa-voice")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "call"):
        p = sub.add_parser(name)
        p.add_argument("to")
        p.add_argument("--purpose", required=True)
        p.add_argument("--consent", default=None)
        p.add_argument("--tz", default=None, help="recipient time zone, e.g. America/Chicago")
        p.add_argument("--expected", action="store_true", help="recipient asked for a call now")
    lg = sub.add_parser("log")
    lg.add_argument("call_id")
    a = ap.parse_args(argv)

    profile, policy = load_profile(), load_policy()
    store = Store(os.getenv("PA_VOICE_DB", "pa_voice.db"))

    if a.cmd == "log":
        print(json.dumps(store.call_record(a.call_id), indent=2))
        return 0

    req = DialRequest(a.to, a.purpose, a.consent, recipient_timezone=a.tz, expected_call=a.expected, requested_by="cli")
    if a.cmd == "check":
        g = PreDialGate(policy, profile, store).check(req)
        print(json.dumps(g.to_log(), indent=2))
        return 0 if g.decision.value == "allow" else 1

    svc = CallService(profile, policy, store, make_dialer(profile.services.telephony))
    p = svc.place_call(req)
    print(json.dumps({"call_id": p.call_id, "decision": p.decision.value, "reasons": p.reasons,
                      "approval_id": p.approval_id, "provider_call_id": p.provider_call_id,
                      "dialer": svc.dialer.name}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
