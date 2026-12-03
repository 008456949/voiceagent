"""Command line: check a number against the gate, or place a (mock) call.

    pa-voice check +12125551234 --purpose "reschedule my dentist appointment" --consent business_line
    pa-voice call  +12125551234 --purpose "..." --consent business_line   # mock unless real calls enabled
    pa-voice log   <call_id>
    pa-voice carrier-check --reader 0 --gateway 192.168.1.20:5060   # read-only SIM + gateway check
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
    cc = sub.add_parser("carrier-check", help="read-only check of the SIM reader, ePDG name and home gateway")
    cc.add_argument("--reader", type=int, default=None, help="PC/SC reader index (needs pyscard)")
    cc.add_argument("--imsi", default=None, help="skip the reader and use this IMSI")
    cc.add_argument("--gateway", default=None, help="home gateway host[:port] to ping over SIP")
    a = ap.parse_args(argv)

    if a.cmd == "carrier-check":
        return carrier_check(a.reader, a.imsi, a.gateway)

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


def carrier_check(reader: int | None, imsi: str | None, gateway: str | None) -> int:
    """Never authenticates, never dials: reads the card, looks up DNS, pings our own gateway."""
    import asyncio

    from pa_voice.carrier.identity import parse_imsi
    from pa_voice.carrier.probe import epdg_resolves, gateway_alive

    out: dict = {}
    mnc_len = None
    if reader is not None:
        from pa_voice.carrier.sim import SimProbe, pcsc_transmit

        info = SimProbe(pcsc_transmit(reader)).read()
        imsi, mnc_len = info.imsi, info.mnc_len
        out["sim"] = {"iccid": info.iccid, "imsi": info.imsi, "apps": info.apps}
    if imsi:
        ident = parse_imsi(imsi, mnc_len)
        out["identity"] = {"epdg": ident.epdg_fqdn, "ims_domain": ident.ims_domain, "impi": ident.impi}
        out["epdg_addresses"] = asyncio.run(epdg_resolves(ident.epdg_fqdn))
    if gateway:
        host, _, port = gateway.partition(":")
        out["gateway_alive"] = asyncio.run(gateway_alive(host, int(port or 5060)))
    print(json.dumps(out, indent=2))
    return 0 if out and out.get("gateway_alive", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
