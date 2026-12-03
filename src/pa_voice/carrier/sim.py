"""Read-only SIM probe over a PC/SC smart-card reader.

Reads the IMSI, the ICCID and which apps the card has (USIM, ISIM). It never
sends AUTHENTICATE, never verifies or changes a PIN, and never writes, so it
cannot lock the card or touch the network. Run it once to confirm the reader
and SIM work before setting up the gateway.

`pyscard` is optional and only imported when a real reader is used. The APDU
building and parsing below are pure, so tests drive them with a fake card.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

USIM_AID_PREFIX = bytes.fromhex("A0000000871002")
ISIM_AID_PREFIX = bytes.fromhex("A0000000871004")

# A card exchange: APDU bytes in, (response data, SW1, SW2) out.
Transmit = Callable[[bytes], tuple[bytes, int, int]]


class SimError(RuntimeError):
    pass


@dataclass
class SimInfo:
    iccid: str = ""
    imsi: str = ""
    mnc_len: int | None = None
    apps: list[str] = field(default_factory=list)  # "USIM", "ISIM", or AID hex

    @property
    def has_isim(self) -> bool:
        return "ISIM" in self.apps


# ---- encoding helpers ---------------------------------------------------------

def swap_nibbles(data: bytes) -> str:
    """BCD with swapped nibbles (ICCID). 0xF is padding."""
    out = []
    for b in data:
        for n in (b & 0x0F, b >> 4):
            if n != 0xF:
                out.append("0123456789ABCDEF"[n])
    return "".join(out)


def decode_imsi(ef: bytes) -> str:
    """EF_IMSI: length byte, then BCD digits; the first nibble is the parity/type."""
    if not ef or ef[0] == 0 or ef[0] == 0xFF:
        raise SimError("EF_IMSI is empty")
    digits = swap_nibbles(ef[1 : 1 + ef[0]])
    return digits[1:]  # drop the parity nibble


def decode_mnc_len(ef_ad: bytes) -> int | None:
    """EF_AD byte 4 (low nibble) is the MNC length, when present."""
    if len(ef_ad) >= 4 and (ef_ad[3] & 0x0F) in (2, 3):
        return ef_ad[3] & 0x0F
    return None


def parse_ef_dir_record(rec: bytes) -> bytes | None:
    """EF_DIR record: 61 L 4F l AID ... ; returns the AID, or None for an empty record."""
    if len(rec) < 4 or rec[0] != 0x61:
        return None
    i, end = 2, 2 + rec[1]
    while i + 2 <= min(end, len(rec)):
        tag, ln = rec[i], rec[i + 1]
        if tag == 0x4F:
            return rec[i + 2 : i + 2 + ln]
        i += 2 + ln
    return None


def app_name(aid: bytes) -> str:
    if aid.startswith(USIM_AID_PREFIX):
        return "USIM"
    if aid.startswith(ISIM_AID_PREFIX):
        return "ISIM"
    return aid.hex().upper()


# ---- APDUs (all read-only) -----------------------------------------------------

def select_fid(fid: int) -> bytes:
    return bytes([0x00, 0xA4, 0x00, 0x04, 0x02, fid >> 8, fid & 0xFF])


def select_aid(aid: bytes) -> bytes:
    return bytes([0x00, 0xA4, 0x04, 0x04, len(aid)]) + aid


def read_binary(length: int) -> bytes:
    return bytes([0x00, 0xB0, 0x00, 0x00, length])


def read_record(n: int, length: int) -> bytes:
    return bytes([0x00, 0xB2, n, 0x04, length])


ALLOWED_INS = {0xA4, 0xB0, 0xB2, 0xC0}  # SELECT, READ BINARY, READ RECORD, GET RESPONSE


class SimProbe:
    def __init__(self, transmit: Transmit):
        self._tx = transmit

    def _send(self, apdu: bytes) -> bytes:
        if apdu[1] not in ALLOWED_INS:  # belt and braces: this probe can only read
            raise SimError(f"refusing non-read APDU INS={apdu[1]:02X}")
        data, sw1, sw2 = self._tx(apdu)
        if sw1 == 0x61:  # more data waiting
            data, sw1, sw2 = self._tx(bytes([0x00, 0xC0, 0x00, 0x00, sw2]))
        if sw1 == 0x6C:  # wrong length: retry with the right one
            data, sw1, sw2 = self._tx(apdu[:4] + bytes([sw2]))
        if (sw1, sw2) != (0x90, 0x00):
            raise SimError(f"card said {sw1:02X}{sw2:02X} to {apdu.hex()}")
        return data

    def _try(self, apdu: bytes) -> bytes | None:
        try:
            return self._send(apdu)
        except SimError:
            return None

    def read(self) -> SimInfo:
        info = SimInfo()
        self._send(select_fid(0x3F00))
        if self._try(select_fid(0x2FE2)) is not None:
            info.iccid = swap_nibbles(self._send(read_binary(10)))
        aids: list[bytes] = []
        if self._try(select_fid(0x2F00)) is not None:
            for n in range(1, 9):
                rec = self._try(read_record(n, 0))  # Le=0: card picks the record size (6C retry)
                if rec is None:
                    break
                aid = parse_ef_dir_record(rec)
                if aid:
                    aids.append(aid)
        info.apps = [app_name(a) for a in aids]
        usim = next((a for a in aids if a.startswith(USIM_AID_PREFIX)), None)
        if usim is None:
            raise SimError("no USIM app on this card; Wi-Fi Calling needs a USIM")
        self._send(select_aid(usim))
        self._send(select_fid(0x6F07))
        info.imsi = decode_imsi(self._send(read_binary(9)))
        if self._try(select_fid(0x6FAD)) is not None:
            info.mnc_len = decode_mnc_len(self._try(read_binary(4)) or b"")
        return info


def pcsc_transmit(reader_index: int = 0) -> Transmit:  # pragma: no cover - needs hardware
    from smartcard.System import readers

    rs = readers()
    if not rs:
        raise SimError("no smart-card reader found (is pcscd running?)")
    conn = rs[reader_index].createConnection()
    conn.connect()

    def tx(apdu: bytes) -> tuple[bytes, int, int]:
        data, sw1, sw2 = conn.transmit(list(apdu))
        return bytes(data), sw1, sw2

    return tx
