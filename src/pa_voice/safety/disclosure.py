"""Fixed AI-assistant disclosure lines and the detectors that trigger them.

The lines are templates filled from the owner profile and the call purpose.
The LLM never writes them, so it cannot reword or skip them. Wording is from
the safety spec (v1, editable).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pa_voice.config import Owner


def _spoken_number(e164: str) -> str:
    """'+14155550100' -> '415 555 0100', so TTS reads it digit-group by group."""
    d = e164.lstrip("+")
    if d.startswith("1") and len(d) == 11:
        d = d[1:]
    if len(d) == 10:
        return f"{d[:3]}, {d[3:6]}, {' '.join(d[6:])}"
    return " ".join(d)


@dataclass(frozen=True)
class Disclosures:
    owner: Owner
    purpose: str
    recorded: bool = True
    inbound: bool = False  # we answered the owner's phone instead of placing a call

    def opening(self) -> str:
        rec = " and this call is recorded and transcribed" if self.recorded else ""
        if self.inbound:
            return (
                f"Hi, you've reached {self.owner.full_name}'s AI assistant. "
                f"I'm not {self.owner.first_name} personally{rec}. "
                f"{self.owner.first_name} can't pick up right now. Who's calling, and what's it about?"
            )
        return (
            f"Hi, this is an AI assistant calling on behalf of {self.owner.full_name}. "
            f"I'm not {self.owner.first_name} personally, I'm their AI assistant{rec}. "
            f"I'm calling about {self.purpose}."
        )

    def merge_instructions(self, number: str) -> str:
        """Spoken to the owner only, before the other party is merged in."""
        return (
            f"Hi {self.owner.first_name}, it's your AI assistant, ready to call about {self.purpose}. "
            f"Tap Add Call, dial {_spoken_number(number)}, then tap Merge. "
            f"When they answer, press pound or say go ahead."
        )

    def merge_timeout(self) -> str:
        return "I didn't hear the call merge, so I'm hanging up. Ask me again when you're ready. Goodbye."

    def identity_answer(self) -> str:
        return (
            f"No, I'm an AI assistant acting for {self.owner.full_name}. I can keep helping, "
            f"or I can have {self.owner.first_name} call you back."
        )

    def closing(self) -> str:
        if self.inbound:
            return (
                f"Thanks, I'll pass this on to {self.owner.first_name}. "
                f"Again, this was {self.owner.full_name}'s AI assistant. Goodbye."
            )
        return (
            f"Thanks for your help. Again, this was {self.owner.full_name}'s AI assistant. "
            f"{self.owner.first_name} can be reached at {_spoken_number(self.owner.callback_number)}. Goodbye."
        )

    def voicemail(self) -> str:
        return (
            f"Hi, this is an AI assistant calling for {self.owner.full_name} about {self.purpose}. "
            f"Please call back at {_spoken_number(self.owner.callback_number)}. "
            f"This message was left by an AI assistant."
        )

    def dnc_ack(self) -> str:
        return (
            f"Understood, I'll make sure {self.owner.first_name}'s assistant doesn't call this "
            f"number again. Sorry for the trouble. Goodbye."
        )

    def sensitive_refusal(self) -> str:
        return (
            f"I'm not able to give that over the phone. "
            f"Can {self.owner.first_name} provide it directly?"
        )

    def emergency(self) -> str:
        return (
            "If this is an emergency, please hang up and dial 9 1 1 now. "
            f"I'm an AI assistant and I'll let {self.owner.first_name} know right away. Goodbye."
        )

    def no_ai(self) -> str:
        return (
            f"I understand. I'll ask {self.owner.first_name} to call you back personally. "
            f"Again, this was {self.owner.full_name}'s AI assistant. Goodbye."
        )


# ---- detectors on what the other party said --------------------------------

_IDENTITY_Q = re.compile(
    r"\b(are you|is this|am i (talking|speaking) (to|with)|is that)\b.{0,40}"
    r"\b(real|human|person|robot|bot|machine|computer|recording|automated|ai|a\.i\.|artificial)\b"
    r"|\b(who am i (talking|speaking) (to|with))\b"
    r"|\bis this (?P<name>[a-z]+)\s*\??$",
    re.IGNORECASE,
)

_DNC = re.compile(
    r"\b(do not|don't|dont|never|stop)\b.{0,20}\b(call|calling|contact|ring)\b.{0,25}\b(me|us|again|this number|here)\b"
    r"|\b(take|remove|put)\b.{0,15}\b(me|us|this number)\b.{0,15}\b(off|from|on)\b.{0,20}\b(list|do not call|dnc)\b"
    r"|\bstop calling\b|\bdo not call list\b|\bunsubscribe\b",
    re.IGNORECASE,
)

_NO_AI = re.compile(
    r"\b(won't|will not|don't|do not|not going to|refuse to)\b.{0,15}\b(talk|speak|deal)\b.{0,15}"
    r"\b(to|with)\b.{0,10}\b(an? )?(ai|a\.i\.|robot|bot|machine|computer)\b",
    re.IGNORECASE,
)

_EMERGENCY = re.compile(
    r"\b(emergency|call 911|call nine one one|someone('s| is) (hurt|dying|bleeding)|heart attack|"
    r"not breathing|overdos|fire\b|kill (myself|himself|herself)|suicid)",
    re.IGNORECASE,
)


def asks_identity(text: str, owner: Owner) -> bool:
    m = _IDENTITY_Q.search(text.strip())
    if not m:
        # "Is this Mimi?" / "Am I speaking with Mimi?"
        names = {owner.first_name.lower(), owner.full_name.lower()}
        t = text.lower()
        return any(re.search(rf"\b(is this|is that|am i .{{0,20}}|are you)\s+{re.escape(n)}\b", t) for n in names)
    return True


def requests_dnc(text: str) -> bool:
    return bool(_DNC.search(text))


def refuses_ai(text: str) -> bool:
    return bool(_NO_AI.search(text))


def reports_emergency(text: str) -> bool:
    return bool(_EMERGENCY.search(text))


# ---- detector on what the agent is about to say ----------------------------


def claims_to_be_human_or_owner(text: str, owner: Owner) -> bool:
    """True if a sentence the LLM wrote claims to be human or to be the owner."""
    t = text.lower()
    first, full = re.escape(owner.first_name.lower()), re.escape(owner.full_name.lower())
    patterns = [
        rf"\b(i am|i'm|this is|it's|yes,? (this is|it's|i am|i'm))\s+({full}|{first})\b(?!'s)(?! ?s\b)",
        r"\b(i am|i'm)\s+(a\s+)?(real\s+)?(human|person|not an? (ai|a\.i\.|bot|robot|assistant))\b",
        r"\bi'?m not (an? )?(ai|a\.i\.|bot|robot|machine)\b",
        r"\byes,? (i am|i'm) (a )?(real|human|person)\b",
    ]
    return any(re.search(p, t) for p in patterns)
