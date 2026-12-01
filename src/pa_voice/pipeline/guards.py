"""Safety guards as Pipecat frame processors.

    transport.input -> STT -> InboundGuard -> user aggregator -> LLM
        -> OutboundGuard -> TTS (locked voice) -> transport.output -> ...

InboundGuard sees what the other party said. It speaks the fixed disclosure
lines (the LLM never writes them), honors do-not-call and emergency reports by
ending the call, and redacts sensitive values before they reach the LLM.

OutboundGuard sees everything headed for the speaker or keypad. It checks each
sentence and DTMF string, replaces any claim to be human or to be the owner
with the fixed disclosure, and drops any attempt to change the voice mid-call.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from loguru import logger
from pipecat.frames.frames import (
    EndWorkerFrame,
    Frame,
    InputDTMFFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    OutputDTMFFrame,
    OutputDTMFUrgentFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSUpdateSettingsFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from pa_voice.config import Owner
from pa_voice.safety import disclosure as disc
from pa_voice.safety import sensitive
from pa_voice.store import Store

Alert = Callable[[str, str], Awaitable[None]]


async def _no_alert(title: str, body: str) -> None:
    logger.info(f"ALERT {title}: {body}")


@dataclass
class CallState:
    """Shared per-call state for both guards and the end_call tool."""

    call_id: str
    to_e164: str
    owner: Owner
    disclosures: disc.Disclosures
    store: Store
    alert: Alert = _no_alert
    secrets: tuple[str, ...] = ()
    safe_values: tuple[str, ...] = ()
    opened: bool = False
    ending: bool = False
    # Merge mode: we rang the owner, who adds `merge_number` with their phone's
    # own Add call + Merge. Nothing reaches the LLM until they say it's merged.
    merge_number: str | None = None
    merged: bool = False
    fixed_lines: set[str] = field(default_factory=set)
    final_lines: set[str] = field(default_factory=set)

    def log(self, kind: str, **data) -> None:
        self.store.log(self.call_id, kind, **data)


FINAL_KINDS = {"closing", "dnc_ack", "emergency", "no_ai", "merge_timeout"}
MERGE_WAIT_SECONDS = 180
_MERGED = re.compile(r"\b(go ahead|they'?re on|you'?re on|merged|go for it)\b", re.IGNORECASE)


def fixed_speech(state: CallState, text: str, kind: str) -> TTSSpeakFrame:
    """A disclosure or other fixed line: uninterruptible, logged, never filtered."""
    f = TTSSpeakFrame(text)
    f.interruptible = False
    state.fixed_lines.add(text)
    if kind in FINAL_KINDS:
        state.final_lines.add(text)
    state.log("disclosure", type=kind, text=text)
    state.log("transcript", role="agent", text=text)
    return f


async def end_call(state: CallState, push: Callable[[Frame], Awaitable[None]], outcome: str) -> None:
    """Closing disclosure, then a graceful end after the speech flushes."""
    if state.ending:
        return
    state.ending = True
    await push(fixed_speech(state, state.disclosures.closing(), "closing"))
    state.log("outcome", outcome=outcome)
    await push(EndWorkerFrame(reason=outcome))


class InboundGuard(FrameProcessor):
    GREETING_MAX_WORDS = 6

    def __init__(self, state: CallState, opening_wait_seconds: float = 3.0, **kwargs):
        super().__init__(**kwargs)
        self.state = state
        self.opening_wait_seconds = opening_wait_seconds
        self._opening_task: asyncio.Task | None = None

    def start_opening_timer(self) -> None:
        """Call when the far end answers. If they stay silent, open anyway."""
        s = self.state
        if s.merge_number and not s.merged:
            if not self._opening_task:
                self._opening_task = self.create_task(self._await_merge(), "merge-wait")
            return
        if self.opening_wait_seconds and not self._opening_task:
            self._opening_task = self.create_task(self._open_after_wait(), "opening-timer")

    async def _await_merge(self) -> None:
        s = self.state
        await self.push_frame(fixed_speech(s, s.disclosures.merge_instructions(s.merge_number), "merge_instructions"))
        await asyncio.sleep(MERGE_WAIT_SECONDS)
        if not s.merged and not s.ending:
            await self._end_with(s.disclosures.merge_timeout(), "merge_timeout", "merge_timeout")

    async def _on_merged(self, how: str) -> None:
        s = self.state
        if s.merged:
            return
        s.merged = True
        s.log("merged", how=how, to=s.merge_number)
        if self._opening_task:
            await self.cancel_task(self._opening_task)
        self._opening_task = None
        await self._open()  # the other party hears the full disclosure first

    async def _open_after_wait(self) -> None:
        await asyncio.sleep(self.opening_wait_seconds)
        await self._open()

    async def _open(self) -> None:
        if self.state.opened or self.state.ending:
            return
        self.state.opened = True
        await self.push_frame(fixed_speech(self.state, self.state.disclosures.opening(), "opening"))

    async def _end_with(self, text: str, kind: str, outcome: str) -> None:
        self.state.ending = True
        await self.push_frame(fixed_speech(self.state, text, kind))
        self.state.log("outcome", outcome=outcome)
        await self.push_frame(EndWorkerFrame(reason=outcome))

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, InterimTranscriptionFrame) and direction == FrameDirection.DOWNSTREAM:
            frame.text = sensitive.redact(frame.text, self.state.secrets)
            await self.push_frame(frame, direction)
            return

        s = self.state
        if s.merge_number and not s.merged and direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, InputDTMFFrame):
                if str(frame.button.value) == "#":
                    await self._on_merged("pound")
                return
            if isinstance(frame, TranscriptionFrame):
                s.log("transcript", role="owner", text=sensitive.redact(frame.text or "", s.secrets))
                if _MERGED.search(frame.text or ""):
                    await self._on_merged("spoken")
                return  # the owner's setup talk never reaches the LLM

        if not (isinstance(frame, TranscriptionFrame) and direction == FrameDirection.DOWNSTREAM):
            await self.push_frame(frame, direction)
            return

        text = frame.text or ""
        clean = sensitive.redact(text, s.secrets)
        s.log("transcript", role="other", text=clean)
        if s.ending:
            return

        if disc.reports_emergency(text):
            await s.alert("Emergency reported on call", f"{s.to_e164}: {clean}")
            await self._end_with(s.disclosures.emergency(), "emergency", "emergency_reported")
            return
        if disc.requests_dnc(text):
            s.store.add_dnc(s.to_e164, s.call_id, clean)
            await s.alert("Do-not-call request", f"{s.to_e164} asked not to be called again.")
            await self._end_with(s.disclosures.dnc_ack(), "dnc_ack", "dnc_requested")
            return
        if disc.refuses_ai(text):
            await s.alert("Callee won't talk to an AI", f"{s.to_e164} asked for you personally.")
            await self._end_with(s.disclosures.no_ai(), "no_ai", "refused_ai")
            return

        if not s.opened:
            await self._open()
            if len(text.split()) <= self.GREETING_MAX_WORDS and not disc.asks_identity(text, s.owner):
                return  # "Hello?" is answered by the opening itself

        if disc.asks_identity(text, s.owner):
            await self.push_frame(fixed_speech(s, s.disclosures.identity_answer(), "on_request"))
        if sensitive.asks_for_sensitive(text):
            s.log("sensitive_request", text=clean)
            await s.alert("They want sensitive details", f"{s.to_e164}: {clean}")
            await self.push_frame(fixed_speech(s, s.disclosures.sensitive_refusal(), "sensitive_refusal"))

        frame.text = clean
        await self.push_frame(frame, direction)


_SENTENCE_END = re.compile(r"([.!?])(\s+|$)")


class OutboundGuard(FrameProcessor):
    """Sits between the LLM and TTS."""

    def __init__(self, state: CallState, **kwargs):
        super().__init__(**kwargs)
        self.state = state
        self._buf = ""
        # Set when the closing line passes through here, in frame order. A shared
        # "ending" flag would race with LLM text already in flight.
        self._closed = False

    async def _flush(self, force: bool) -> None:
        while True:
            m = _SENTENCE_END.search(self._buf)
            if not m and not force:
                return
            if m:
                sentence, self._buf = self._buf[: m.end()], self._buf[m.end() :]
            else:
                sentence, self._buf = self._buf, ""
            if sentence.strip():
                await self._emit(sentence)
            if not self._buf:
                return

    async def _emit(self, sentence: str) -> None:
        s = self.state
        if disc.claims_to_be_human_or_owner(sentence, s.owner):
            s.log("blocked_output", reason="identity claim", text=sentence)
            await self.push_frame(fixed_speech(s, s.disclosures.identity_answer(), "on_request"))
            return
        verdict = sensitive.check_output(sentence, s.secrets, s.safe_values)
        if not verdict.allowed:
            s.log("blocked_output", reason=verdict.reason)
            await s.alert("Blocked a sensitive value", "The agent tried to say something sensitive; you may need to follow up.")
            await self.push_frame(fixed_speech(s, s.disclosures.sensitive_refusal(), "sensitive_refusal"))
            return
        s.log("transcript", role="agent", text=sentence.strip())
        await self.push_frame(LLMTextFrame(sentence))

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        s = self.state

        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, InterruptionFrame):
            self._buf = ""
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMTextFrame):
            if self._closed:
                return  # nothing after the closing line
            self._buf += frame.text
            await self._flush(force=False)
            return

        if isinstance(frame, LLMFullResponseEndFrame):
            await self._flush(force=True)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TTSSpeakFrame) and frame.text in s.fixed_lines:
            if self._closed:
                return
            if frame.text in s.final_lines:
                await self._flush(force=True)
                self._closed = True
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TTSSpeakFrame) and frame.text not in s.fixed_lines:
            verdict = sensitive.check_output(frame.text, s.secrets, s.safe_values)
            if not verdict.allowed or disc.claims_to_be_human_or_owner(frame.text, s.owner):
                s.log("blocked_output", reason=verdict.reason or "identity claim")
                return

        if isinstance(frame, (OutputDTMFFrame, OutputDTMFUrgentFrame)):
            digits = "".join(str(getattr(b, "value", b)) for b in (frame.buttons or []))
            verdict = sensitive.check_dtmf(digits, s.secrets, s.safe_values)
            if not verdict.allowed:
                s.log("blocked_output", reason=f"dtmf: {verdict.reason}")
                return
            s.log("dtmf", digits=digits)

        if isinstance(frame, TTSUpdateSettingsFrame):
            # One voice: no mid-call voice, model or provider changes.
            s.log("blocked_output", reason="voice change attempt")
            return

        await self.push_frame(frame, direction)
