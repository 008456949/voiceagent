"""The per-call voice pipeline.

Started from the Pipecat CLI scaffold (`pipecat init --bot-type telephony -t twilio
-m cascade --stt deepgram_stt --llm anthropic_llm --tts elevenlabs_tts`) and
changed in place: the safety guards wrap the LLM, the opening line is a fixed
disclosure instead of an LLM greeting, and an `end_call` tool closes with the
fixed closing line.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.llm_service import FunctionCallParams
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from pa_voice.config import Policy, Profile
from pa_voice.pipeline.guards import CallState, InboundGuard, OutboundGuard, end_call
from pa_voice.providers import build_services
from pa_voice.safety.sensitive import redact


@dataclass
class Brief:
    """Stage-1 brief. Stage 2 builds this from notes, calendar and contacts."""

    purpose: str
    objective: str = ""
    facts: list[str] = field(default_factory=list)
    settle_for: str = ""
    boundaries: list[str] = field(default_factory=list)
    safe_values: list[str] = field(default_factory=list)  # OK to say/key: order no., ZIP
    inbound: bool = False  # answering the owner's phone: take a message


def inbound_brief(caller: str = "") -> Brief:
    return Brief(
        purpose="taking a message because the owner could not pick up",
        objective="Find out who is calling, what it is about, and the best number and time to call back.",
        facts=[f"Caller ID shown: {caller or 'unknown'}"],
        boundaries=["Do not agree to anything, book anything, or share the owner's whereabouts or schedule."],
        inbound=True,
    )


def system_instruction(profile: Profile, brief: Brief, secrets: tuple[str, ...]) -> str:
    o = profile.owner
    how = "that you answered because they could not pick up" if brief.inbound else "you placed on their behalf"
    lines = [
        f"You are the AI phone assistant of {o.full_name}, on a live phone call {how}.",
        f"Purpose of the call: {brief.purpose}.",
    ]
    if brief.objective:
        lines.append(f"Objective: {brief.objective}")
    if brief.facts:
        lines.append("Facts you may use: " + "; ".join(brief.facts))
    if brief.settle_for:
        lines.append(f"Acceptable fallback: {brief.settle_for}")
    if brief.boundaries:
        lines.append("Hard boundaries: " + "; ".join(brief.boundaries))
    lines += [
        "Rules you must follow:",
        f"- You are an AI assistant, not {o.first_name} and not a human. Never say or imply otherwise.",
        ("- The system already speaks the opening disclosure, the answer to 'are you a real person', "
        "and the closing line. Do not repeat or reword them; just continue the task."),
        ("- Never give card numbers, PINs, passwords, verification codes, bank details or Social "
        f"Security numbers. If asked, say {o.first_name} will provide it directly."),
        ("- Do not agree to anything outside the purpose, the fallback, or the boundaries. If unsure, "
        f"say you'll check with {o.first_name} and get back to them."),
        ("- When the task is done or cannot progress, briefly confirm what was agreed, then call the "
        "end_call tool. Do not say goodbye yourself; the closing line is added for you."),
        ("- Your words are spoken aloud on a phone call: one or two short sentences per turn, plain "
        "speech, no lists, emojis, or formatting."),
    ]
    return redact("\n".join(lines), secrets)


def build_pipeline(transport: BaseTransport, *, state: CallState, profile: Profile, policy: Policy, brief: Brief):
    """Assemble the scaffold's cascade pipeline with the guards around the LLM."""
    stt, llm, tts = build_services(profile, system_instruction(profile, brief, state.secrets))

    async def end_call_tool(params: FunctionCallParams, outcome: str = "completed"):
        """End the call once the task is done, or when it cannot make progress.

        Args:
            outcome: Short label for how the call went, e.g. "completed", "no_answer_needed", "could_not_complete".
        """
        await params.result_callback({"ending": True})
        await end_call(state, params.llm.push_frame, outcome or "completed")

    context = LLMContext(tools=[end_call_tool])
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )

    inbound = InboundGuard(state, opening_wait_seconds=policy.opening_wait_seconds)
    outbound = OutboundGuard(state)

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            inbound,
            user_aggregator,
            llm,
            outbound,
            tts,
            transport.output(),
            assistant_aggregator,
        ]
    )

    return pipeline, inbound


async def run_bot(
    transport: BaseTransport,
    *,
    state: CallState,
    profile: Profile,
    policy: Policy,
    brief: Brief,
    handle_sigint: bool = False,
    dial_out: str | None = None,
    sample_rate: int = 8000,
) -> None:
    logger.info(f"Starting call {state.call_id} to {state.to_e164}")
    pipeline, inbound = build_pipeline(transport, state=state, profile=profile, policy=policy, brief=brief)
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
            audio_in_sample_rate=sample_rate,
            audio_out_sample_rate=sample_rate,
        ),
    )
    runner = WorkerRunner(handle_sigint=handle_sigint)
    await runner.add_workers(worker)

    async def max_duration():
        await asyncio.sleep(policy.max_call_minutes * 60)
        await end_call(state, lambda f: worker.queue_frames([f]), "max_duration")

    timer: asyncio.Task | None = None

    async def answered():
        nonlocal timer
        if timer:  # SIP fires both answered and client-connected
            return
        state.log("answered")
        inbound.start_opening_timer()
        timer = asyncio.create_task(max_duration())

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        await answered()

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        if not state.ending:
            state.log("outcome", outcome="hung_up_by_other_party")
        if timer:
            timer.cancel()
        await runner.cancel()

    if dial_out:
        # SIP: the bot is the phone. Dial once the SIP account is ready; the
        # number was already approved by the pre-dial gate.
        @transport.event_handler("on_connected")
        async def on_connected(transport, *args):
            state.log("dialing", transport="sip")
            _, error = await transport.start_dialout({"phoneNumber": dial_out})
            if error:
                state.log("outcome", outcome="failed", error=str(error))
                await runner.cancel()

        @transport.event_handler("on_dialout_answered")
        async def on_dialout_answered(transport, data):
            await answered()

    if dial_out or getattr(transport, "dials_itself", False):
        # SIP, or the owner's phone over Bluetooth: the transport reports how dialing went.
        @transport.event_handler("on_dialout_error")
        async def on_dialout_error(transport, data):
            state.log("outcome", outcome="failed", error=str(data))
            await runner.cancel()

        @transport.event_handler("on_dialout_stopped")
        async def on_dialout_stopped(transport, data):
            if timer is None and not state.ending:
                state.log("outcome", outcome="no_answer")
            await runner.cancel()

    await runner.run()
