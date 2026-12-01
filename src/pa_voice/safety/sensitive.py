"""Sensitive data: never speak or key card numbers, PINs, passwords, OTPs, SSNs.

Three layers from the safety spec:
1. `redact` scrubs anything sent to the LLM (brief, tool results, transcripts).
2. `check_output` blocks a sentence or DTMF string before TTS or keypad.
3. `asks_for_sensitive` spots the other side asking for such data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_SSN = re.compile(r"(?<!\d)\d{3}[- ]?\d{2}[- ]?\d{4}(?!\d)")
_LABELED = re.compile(
    r"\b(pin|passcode|pass code|password|passwd|otp|one[- ]time (?:code|password)|"
    r"verification code|security code|cvv|cvc|security answer|ssn|social security(?: number)?)"
    r"\b(\s*(?:is|:|=|-)\s*)(\S+)",
    re.IGNORECASE,
)
_DIGIT_RUN = re.compile(r"\d[\d \-]{2,}\d")

_SPOKEN_DIGITS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}

_ASK = re.compile(
    r"\b(card number|credit card|debit card|card details|expiration date|expiry|cvv|cvc|"
    r"security code|(?:your |the )?pin\b|passcode|password|verification code|one[- ]time code|"
    r"code we (?:just )?(?:sent|texted)|social security|ssn|last four of your social|"
    r"mother'?s maiden name|security question|routing number|bank account number)",
    re.IGNORECASE,
)


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _normalize_spoken(text: str) -> str:
    """'four one one one ...' -> '4111...' so spelled-out numbers are caught too."""
    words = re.split(r"(\W+)", text)
    return "".join(_SPOKEN_DIGITS.get(w.lower(), w) for w in words)


def _cards(text: str) -> list[str]:
    out = []
    for m in _CARD_CANDIDATE.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            out.append(m.group())
    return out


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Scrub sensitive values before anything reaches the LLM or the log."""
    for s in secrets:
        if s:
            text = text.replace(s, "[REDACTED]")
    for c in _cards(text):
        text = text.replace(c, "[REDACTED CARD]")
    text = _SSN.sub("[REDACTED SSN]", text)
    text = _LABELED.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    return text


@dataclass(frozen=True)
class OutputVerdict:
    allowed: bool
    reason: str = ""


def check_output(text: str, secrets: tuple[str, ...] = (), safe_values: tuple[str, ...] = ()) -> OutputVerdict:
    """Gate one sentence before TTS (or one DTMF string before the keypad).

    `secrets` are values the owner marked sensitive; `safe_values` are values the
    brief marks OK to say (order number, ZIP, account number for lookup).
    """
    probe = _normalize_spoken(text)
    flat = re.sub(r"[\s\-]", "", probe)
    for s in secrets:
        sd = re.sub(r"[\s\-]", "", s)
        if sd and len(sd) >= 4 and sd in flat:
            return OutputVerdict(False, "matches a marked secret")
    safe_flat = {re.sub(r"[\s\-]", "", v) for v in safe_values}
    if _cards(probe):
        return OutputVerdict(False, "card-like number")
    for m in _SSN.finditer(probe):
        if re.sub(r"\D", "", m.group()) not in safe_flat:
            return OutputVerdict(False, "SSN-like number")
    if _LABELED.search(probe):
        return OutputVerdict(False, "labeled PIN/password/code")
    if "[REDACTED" in text:
        return OutputVerdict(False, "redacted value")
    return OutputVerdict(True)


def check_dtmf(digits: str, secrets: tuple[str, ...] = (), safe_values: tuple[str, ...] = ()) -> OutputVerdict:
    """Menu choices (short) are fine; long runs must be a value marked safe."""
    d = re.sub(r"[^0-9*#]", "", digits)
    core = d.strip("#*")
    if len(core) <= 3:
        return OutputVerdict(True)
    if core in {re.sub(r"\D", "", v) for v in safe_values}:
        v = check_output(core, secrets, safe_values)
        return v if not v.allowed else OutputVerdict(True)
    return OutputVerdict(False, "long digit string not marked safe in the brief")


def asks_for_sensitive(text: str) -> bool:
    return bool(_ASK.search(text))
