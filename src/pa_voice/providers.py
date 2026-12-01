"""Swappable speech, voice and LLM providers.

Each slot maps a config word to a factory that builds a Pipecat service. To add
a provider (Cartesia, AssemblyAI, a self-hosted model...), add one entry here;
Pipecat already ships the service classes, so an entry is a few lines.
API keys come from the environment.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from pa_voice.config import Profile, VoiceProfile


def _env(name: str) -> str:
    v = os.getenv(name)
    if not v:
        raise RuntimeError(f"Missing {name}. Add it to .env (see .env.example).")
    return v


# ---- speech to text ---------------------------------------------------------
def _deepgram_stt():
    from pipecat.services.deepgram.stt import DeepgramSTTService

    return DeepgramSTTService(api_key=_env("DEEPGRAM_API_KEY"))


STT: dict[str, Callable] = {"deepgram": _deepgram_stt}


# ---- voice (TTS with the cloned voice) --------------------------------------
def _elevenlabs_tts(voice: VoiceProfile):
    from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

    return ElevenLabsTTSService(
        api_key=_env("ELEVENLABS_API_KEY"),
        settings=ElevenLabsTTSService.Settings(
            voice=voice.voice_id,
            model=voice.model,
            stability=voice.stability,
            similarity_boost=voice.similarity_boost,
        ),
    )


TTS: dict[str, Callable] = {"elevenlabs": _elevenlabs_tts}


# ---- LLM brain --------------------------------------------------------------
def _anthropic_llm(model: str, system_instruction: str):
    from pipecat.services.anthropic.llm import AnthropicLLMService

    return AnthropicLLMService(
        api_key=_env("ANTHROPIC_API_KEY"),
        settings=AnthropicLLMService.Settings(model=model, system_instruction=system_instruction),
    )


LLM: dict[str, Callable] = {"anthropic": _anthropic_llm}


def build_services(profile: Profile, system_instruction: str):
    s = profile.services
    if profile.voice.provider != s.tts:
        raise RuntimeError(
            f"Voice profile is for {profile.voice.provider!r} but TTS is {s.tts!r}. "
            "One voice: clone the voice on the TTS provider you use."
        )
    return (
        STT[s.stt](),
        LLM[s.llm](s.llm_model, system_instruction),
        TTS[s.tts](profile.voice),
    )
