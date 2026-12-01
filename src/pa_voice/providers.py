"""Swappable speech, voice and LLM providers.

Each slot maps a config word to a factory that builds a Pipecat service.
Pipecat ships the service classes, so adding a provider is a few lines here.

Defaults are free and run on a CPU: Moonshine for speech-to-text and Pocket TTS
for the cloned voice. Claude Haiku 5.5 stays the default brain because it costs
about a tenth of a cent per call minute and follows the safety rules well;
Ollama runs a local model instead if you have a GPU.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from pa_voice.config import ROOT, Profile, VoiceProfile


def _env(name: str) -> str:
    v = os.getenv(name)
    if not v:
        raise RuntimeError(f"Missing {name}. Add it to .env (see .env.example).")
    return v


# ---- speech to text ---------------------------------------------------------
def _moonshine_stt():
    # Local ONNX model on the CPU, MIT licensed, no API key.
    from pipecat.services.moonshine.stt import MoonshineSTTService

    return MoonshineSTTService()


def _whisper_stt():
    # Local faster-whisper; use with a GPU for phone-call latency.
    from pipecat.services.whisper.stt import WhisperSTTService

    return WhisperSTTService()


def _deepgram_stt():
    from pipecat.services.deepgram.stt import DeepgramSTTService

    return DeepgramSTTService(api_key=_env("DEEPGRAM_API_KEY"))


STT: dict[str, Callable] = {"moonshine": _moonshine_stt, "whisper": _whisper_stt, "deepgram": _deepgram_stt}


# ---- voice (TTS with the cloned voice) --------------------------------------
def _voice_path(voice_id: str) -> str:
    p = Path(voice_id)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        raise RuntimeError(f"Voice sample {p} not found. Record 10-30 s of your voice as a WAV.")
    return str(p)


def _pocket_tts(voice: VoiceProfile):
    # Kyutai Pocket TTS: CPU-only, streams, clones from a WAV prompt.
    from pipecat.services.pocket_tts.tts import PocketTTSService

    return PocketTTSService(settings=PocketTTSService.Settings(voice=_voice_path(voice.voice_id)))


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


def _xtts(voice: VoiceProfile):
    # Coqui XTTS-v2 behind its streaming server (needs a GPU for phone latency).
    # voice_id is the speaker name registered on that server from your WAV.
    # Model license (Coqui Public Model License) is non-commercial: personal use only.
    import aiohttp
    from pipecat.services.xtts.tts import XTTSService

    return XTTSService(
        aiohttp_session=aiohttp.ClientSession(),
        base_url=os.getenv("XTTS_BASE_URL", "http://localhost:8000"),
        settings=XTTSService.Settings(voice=voice.voice_id),
    )


TTS: dict[str, Callable] = {"pocket_tts": _pocket_tts, "xtts": _xtts, "elevenlabs": _elevenlabs_tts}


# ---- LLM brain --------------------------------------------------------------
def _anthropic_llm(model: str, system_instruction: str):
    from pipecat.services.anthropic.llm import AnthropicLLMService

    return AnthropicLLMService(
        api_key=_env("ANTHROPIC_API_KEY"),
        settings=AnthropicLLMService.Settings(model=model, system_instruction=system_instruction),
    )


def _ollama_llm(model: str, system_instruction: str):
    from pipecat.services.ollama.llm import OLLamaLLMService

    return OLLamaLLMService(
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        settings=OLLamaLLMService.Settings(model=model, system_instruction=system_instruction),
    )


LLM: dict[str, Callable] = {"anthropic": _anthropic_llm, "ollama": _ollama_llm}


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
