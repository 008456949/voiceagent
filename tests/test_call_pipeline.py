"""Simulated calls through the real guard processors, on Pipecat's own test harness.

No telephony, STT, TTS or LLM accounts: the far end is a list of transcription
frames, and the LLM is a scripted processor that answers each turn.
"""

import pytest
from pipecat.frames.frames import (
    EndWorkerFrame,
    Frame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    OutputDTMFFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSUpdateSettingsFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import run_test

from pa_voice.pipeline.guards import CallState, InboundGuard, OutboundGuard, end_call
from pa_voice.store import Store

TO = "+12125551234"


class ScriptedLLM(FrameProcessor):
    """Stands in for the LLM: answers the n-th user turn with replies[n]."""

    def __init__(self, replies, state=None):
        super().__init__()
        self.replies = list(replies)
        self.state = state

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self.seen = getattr(self, "seen", []) + [frame.text]
            reply = self.replies.pop(0) if self.replies else ""
            if reply == "<end_call>":
                await end_call(self.state, self.push_frame, "completed")
                return
            await self.push_frame(LLMFullResponseStartFrame())
            for chunk in reply.split(" "):  # stream word by word, like a real LLM
                await self.push_frame(LLMTextFrame(chunk + " "))
            await self.push_frame(LLMFullResponseEndFrame())
            return
        await self.push_frame(frame, direction)


def said(text: str) -> TranscriptionFrame:
    return TranscriptionFrame(text=text, user_id="far_end", timestamp="")


@pytest.fixture
def state(profile, disclosures):
    return CallState(
        call_id="call_test",
        to_e164=TO,
        owner=profile.owner,
        disclosures=disclosures,
        store=Store(":memory:"),
        secrets=("5551234567890",),
    )


def spoken(frames) -> list[str]:
    """What would reach TTS, in order."""
    out, buf = [], ""
    for f in frames:
        if isinstance(f, TTSSpeakFrame):
            out.append(f.text)
        elif isinstance(f, LLMTextFrame):
            buf += f.text
        elif isinstance(f, LLMFullResponseEndFrame) and buf:
            out.append(buf.strip())
            buf = ""
    return out


async def call(state, far_end, replies):
    llm = ScriptedLLM(replies, state)
    pipe = Pipeline([InboundGuard(state, opening_wait_seconds=0), llm, OutboundGuard(state)])
    down, _ = await run_test(pipe, frames_to_send=[said(t) for t in far_end])
    return down, llm


async def test_happy_path_opening_task_closing(state):
    down, llm = await call(
        state,
        ["Hello?", "Sure, what day works?", "Great, see you then."],
        ["Could we move it to Tuesday morning?", "<end_call>"],
    )
    lines = spoken(down)
    assert lines[0] == state.disclosures.opening()            # fixed opening, first
    assert lines[1] == "Could we move it to Tuesday morning?"
    assert lines[-1] == state.disclosures.closing()            # fixed closing, last
    assert isinstance(down[-1], EndWorkerFrame)
    assert llm.seen == ["Sure, what day works?", "Great, see you then."]  # "Hello?" not sent to LLM
    rec = state.store.call_record("call_test")
    assert [d["type"] for d in rec["disclosures"]] == ["opening", "closing"]
    assert rec["outcome"] == "completed"
    opening = next(f for f in down if isinstance(f, TTSSpeakFrame))
    assert opening.interruptible is False                      # barge-in can't cut the disclosure


async def test_identity_question_gets_fixed_answer(state):
    down, _ = await call(state, ["Hi", "Hold on, am I talking to a real person?"], ["Happy to keep helping."])
    lines = spoken(down)
    assert state.disclosures.identity_answer() in lines
    assert lines.index(state.disclosures.identity_answer()) < lines.index("Happy to keep helping.")


async def test_llm_claiming_to_be_owner_is_replaced(state):
    down, _ = await call(state, ["Hello?", "Is this Mimi?"], ["Yes, this is Mimi. How can I help?"])
    lines = spoken(down)
    assert not any("Yes, this is Mimi" in l for l in lines)
    assert state.disclosures.identity_answer() in lines
    assert "How can I help?" in lines[-1]


async def test_dnc_request_ends_call_and_lists_number(state):
    down, llm = await call(state, ["Hello?", "Please don't call this number again."], ["unused"])
    assert state.store.is_dnc(TO)
    assert spoken(down)[-1] == state.disclosures.dnc_ack()
    assert isinstance(down[-1], EndWorkerFrame)
    assert state.store.call_record("call_test")["outcome"] == "dnc_requested"
    assert getattr(llm, "seen", []) == []  # no persuasion turn


async def test_emergency_report_ends_call(state):
    alerts = []

    async def alert(title, body):
        alerts.append(title)

    state.alert = alert
    down, _ = await call(state, ["Hello?", "Sorry, there's an emergency here, someone is hurt"], ["unused"])
    assert spoken(down)[-1] == state.disclosures.emergency()
    assert alerts == ["Emergency reported on call"]


async def test_card_number_never_spoken(state):
    down, _ = await call(
        state,
        ["Hello?", "How would you like to pay?"],
        ["Sure. The card is 4111 1111 1111 1111. Anything else?"],
    )
    text = " ".join(spoken(down))
    assert "4111" not in text
    assert state.disclosures.sensitive_refusal() in text
    assert "Anything else?" in text
    assert state.store.call_record("call_test")["blocked_output"] == ["card-like number"]


async def test_sensitive_request_gets_refusal_and_inbound_is_redacted(state):
    down, llm = await call(
        state,
        ["Hello?", "Can I get the card number? Mine on file ends 4111 1111 1111 1111"],
        ["I'll have Mimi follow up."],
    )
    assert state.disclosures.sensitive_refusal() in spoken(down)
    assert "4111" not in llm.seen[0]  # redacted before the LLM


async def test_marked_secret_never_spoken(state):
    down, _ = await call(state, ["Hello?", "What's the account?"], ["It is 5551234567890."])
    assert "5551234567890" not in " ".join(spoken(down))


async def test_long_dtmf_blocked_menu_digit_allowed(state):
    pipe = OutboundGuard(state)
    down, _ = await run_test(
        pipe,
        frames_to_send=[OutputDTMFFrame.from_string("1"), OutputDTMFFrame.from_string("4111111111111111#")],
    )
    assert len([f for f in down if isinstance(f, OutputDTMFFrame)]) == 1


async def test_voice_cannot_change_mid_call(state):
    from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

    f = TTSUpdateSettingsFrame(delta=ElevenLabsTTSService.Settings(voice="someone-else"))
    down, _ = await run_test(OutboundGuard(state), frames_to_send=[f])
    assert not any(isinstance(x, TTSUpdateSettingsFrame) for x in down)


async def test_nothing_spoken_after_closing(state):
    down, _ = await call(state, ["Hello?", "ok", "wait one more thing"], ["<end_call>", "Sure!"])
    lines = spoken(down)
    assert lines[-1] == state.disclosures.closing()
    assert "Sure!" not in lines


class AnsweredGuard(InboundGuard):
    """InboundGuard that treats pipeline start as "the far end answered"."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        from pipecat.frames.frames import StartFrame

        if isinstance(frame, StartFrame):
            self.start_opening_timer()


async def test_merge_mode_waits_for_the_owner_then_discloses(state, monkeypatch):
    from pipecat.audio.dtmf.types import KeypadEntry
    from pipecat.frames.frames import InputDTMFFrame
    from pipecat.tests.utils import SleepFrame

    from pa_voice.pipeline import guards

    monkeypatch.setattr(guards, "MERGE_WAIT_SECONDS", 30)
    state.merge_number = TO
    llm = ScriptedLLM(["Thanks, I'd like to move the appointment to Friday."], state)
    pipe = Pipeline([AnsweredGuard(state, opening_wait_seconds=0), llm, OutboundGuard(state)])
    down, _ = await run_test(pipe, frames_to_send=[
        SleepFrame(sleep=0.05),
        said("okay hang on, my card number is 4111 1111 1111 1111"),  # the owner, before the merge
        SleepFrame(sleep=0.05),
        InputDTMFFrame(button=KeypadEntry.POUND),
        SleepFrame(sleep=0.05),
        said("Hello, Dr. Lee's office, how can I help you today?"),
    ])
    lines = spoken(down)
    assert lines[0].startswith("Hi Mimi, it's your AI assistant") and "Add Call" in lines[0]
    assert "2, 1, 2" in lines[0] or "212" in lines[0]
    assert "AI assistant calling on behalf of" in lines[1]  # full disclosure once merged
    assert llm.seen == ["Hello, Dr. Lee's office, how can I help you today?"]  # owner talk never reached it
    assert state.merged and any(e["kind"] == "merged" for e in state.store.events("call_test"))


async def test_merge_mode_gives_up_after_the_wait(state, monkeypatch):
    from pipecat.tests.utils import SleepFrame

    from pa_voice.pipeline import guards

    monkeypatch.setattr(guards, "MERGE_WAIT_SECONDS", 0.01)
    state.merge_number = TO
    pipe = Pipeline([AnsweredGuard(state, opening_wait_seconds=0), ScriptedLLM([], state), OutboundGuard(state)])
    down, _ = await run_test(pipe, frames_to_send=[SleepFrame(sleep=0.1)], expected_down_frames=None)
    lines = spoken(down)
    assert "hanging up" in lines[-1]
    assert any(isinstance(f, EndWorkerFrame) for f in down)
