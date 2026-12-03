"""Health checks for the carrier line, safe to run any time.

- gateway_alive: one SIP OPTIONS ping to the home gateway (our own box).
- epdg_resolves: a DNS lookup of the carrier's public ePDG name. DNS only:
  nothing is sent to the carrier itself.
"""

from __future__ import annotations

import asyncio
import secrets
import socket


def options_request(target_host: str, target_port: int, local_host: str, local_port: int) -> bytes:
    branch = "z9hG4bK" + secrets.token_hex(8)
    tag = secrets.token_hex(4)
    call_id = secrets.token_hex(8)
    uri = f"sip:{target_host}:{target_port}"
    return (
        f"OPTIONS {uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {local_host}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:pa-voice@{local_host}>;tag={tag}\r\n"
        f"To: <{uri}>\r\n"
        f"Call-ID: {call_id}@pa-voice\r\n"
        f"CSeq: 1 OPTIONS\r\n"
        f"Accept: application/sdp\r\n"
        f"Content-Length: 0\r\n\r\n"
    ).encode()


def status_code(reply: bytes) -> int | None:
    first = reply.split(b"\r\n", 1)[0].decode(errors="replace").split()
    if len(first) >= 2 and first[0].startswith("SIP/2.0") and first[1].isdigit():
        return int(first[1])
    return None


class _Once(asyncio.DatagramProtocol):
    def __init__(self):
        self.reply: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data, addr):
        if not self.reply.done():
            self.reply.set_result(data)


async def gateway_alive(host: str, port: int = 5060, timeout: float = 2.0) -> bool:
    """True if the gateway answers SIP at all (any final response counts: it is up)."""
    loop = asyncio.get_running_loop()
    try:
        tr, proto = await loop.create_datagram_endpoint(_Once, remote_addr=(host, port))
    except OSError:
        return False
    try:
        lh, lp = tr.get_extra_info("sockname")[:2]
        tr.sendto(options_request(host, port, lh, lp))
        code = status_code(await asyncio.wait_for(proto.reply, timeout))
        return code is not None and code >= 200
    except (TimeoutError, OSError):
        return False
    finally:
        tr.close()


async def epdg_resolves(fqdn: str) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(fqdn, 500, proto=socket.IPPROTO_UDP)
    except socket.gaierror:
        return []
    return sorted({i[4][0] for i in infos})
