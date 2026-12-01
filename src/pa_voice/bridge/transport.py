"""A Pipecat transport whose "line" is the user's own phone over Bluetooth.

Call control goes through `Telephony` (dial, answer, hang up, keypad tones).
Call audio is the Bluetooth SCO link, which PipeWire exposes as an ordinary
source and sink while a call is up; we stream it with `parec` / `pacat`
(pipewire-pulse), 16-bit mono PCM, no native build needed.

Events, so `run_bot` treats it like any other telephony transport:
  on_client_connected     the call is active (they answered, or we answered)
  on_client_disconnected  the call ended after it was connected
  on_dialout_error        the phone refused to dial
  on_dialout_stopped      the call ended before anyone answered
"""

from __future__ import annotations

import asyncio
import re
import subprocess

from loguru import logger
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    InputAudioRawFrame,
    OutputAudioRawFrame,
    OutputDTMFFrame,
    OutputDTMFUrgentFrame,
    StartFrame,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.transports.base_input import BaseInputTransport
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import BaseTransport, TransportParams

from pa_voice.bridge.telephony import ENDED, CallEvent, Telephony


def _addr_key(s: str) -> str:
    return re.sub(r"[^0-9A-F]", "", s.upper())


def _pactl(kind: str) -> str:
    return subprocess.run(
        ["pactl", "list", "short", kind], capture_output=True, text=True, check=True, timeout=5
    ).stdout


def pick_call_nodes(sources: str, sinks: str, address: str = "") -> tuple[str | None, str | None]:
    """From `pactl list short sources|sinks`, the phone's call source and sink.

    Bluetooth nodes are named bluez_input.<ADDR>... / bluez_output.<ADDR>...;
    the call (SCO) nodes are mono, music (A2DP) nodes are stereo.
    """
    want = _addr_key(address)

    def pick(listing: str) -> str | None:
        best = None
        for line in listing.splitlines():
            cols = line.split("\t")
            if len(cols) < 2:
                continue
            name = cols[1]
            if not name.startswith("bluez_") or name.endswith(".monitor") or "a2dp" in name:
                continue
            if want and want not in _addr_key(name):
                continue
            mono = any(re.search(r"\b1ch\b", c) for c in cols[2:])
            if mono:
                return name
            best = best or name
        return best

    return pick(sources), pick(sinks)


async def find_call_nodes(address: str, tries: int = 15, delay: float = 0.3) -> tuple[str, str]:
    """The SCO nodes appear a moment after the call goes active, so poll briefly."""
    for _ in range(tries):
        src, sink = pick_call_nodes(
            await asyncio.to_thread(_pactl, "sources"), await asyncio.to_thread(_pactl, "sinks"), address
        )
        if src and sink:
            return src, sink
        await asyncio.sleep(delay)
    raise RuntimeError(
        "Call is up but no Bluetooth call audio appeared in PipeWire. "
        "Check that the phone is connected for calls (hands-free), not only for media."
    )


class _Input(BaseInputTransport):
    def __init__(self, bridge: PhoneBridgeTransport, params: TransportParams):
        super().__init__(params)
        self._bridge = bridge
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None

    async def start(self, frame: StartFrame):
        await super().start(frame)
        await self.set_transport_ready(frame)
        await self._bridge._begin()

    async def open_audio(self, source: str) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            *self._bridge.record_cmd(source, self.sample_rate),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._reader = self.create_task(self._read(), "phone-audio-in")

    async def _read(self) -> None:
        chunk = int(self.sample_rate / 50) * 2  # 20 ms of 16-bit mono
        while self._proc and self._proc.stdout:
            try:
                data = await self._proc.stdout.readexactly(chunk)
            except asyncio.IncompleteReadError:
                return
            await self.push_audio_frame(
                InputAudioRawFrame(audio=data, sample_rate=self.sample_rate, num_channels=1)
            )

    async def close_audio(self) -> None:
        if self._reader:
            await self.cancel_task(self._reader)
            self._reader = None
        await _stop(self._proc)
        self._proc = None

    async def stop(self, frame: EndFrame):
        await super().stop(frame)
        await self.close_audio()
        await self._bridge.hangup()

    async def cancel(self, frame: CancelFrame):
        await super().cancel(frame)
        await self.close_audio()
        await self._bridge.hangup()


class _Output(BaseOutputTransport):
    def __init__(self, bridge: PhoneBridgeTransport, params: TransportParams):
        super().__init__(params)
        self._bridge = bridge
        self._proc: asyncio.subprocess.Process | None = None

    async def start(self, frame: StartFrame):
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def open_audio(self, sink: str) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            *self._bridge.play_cmd(sink, self.sample_rate),
            stdin=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

    async def close_audio(self) -> None:
        await _stop(self._proc)
        self._proc = None

    async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
        if not self._proc or not self._proc.stdin:
            return False  # not connected yet: drop, like a phone with no call
        try:
            self._proc.stdin.write(frame.audio)
            await self._proc.stdin.drain()
            return True
        except (BrokenPipeError, ConnectionResetError):
            return False

    # Keypad tones go to the phone as HFP commands (AT+VTS), not as audio.
    def _supports_native_dtmf(self) -> bool:
        return True

    async def _write_dtmf_native(self, frame: OutputDTMFFrame | OutputDTMFUrgentFrame):
        await self._bridge.phone.send_tones(str(frame.button.value))

    async def stop(self, frame: EndFrame):
        await super().stop(frame)
        await self.close_audio()
        await self._bridge.hangup()

    async def cancel(self, frame: CancelFrame):
        await super().cancel(frame)
        await self.close_audio()
        await self._bridge.hangup()


async def _stop(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    if proc.stdin:
        proc.stdin.close()
    proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 2)
    except TimeoutError:
        proc.kill()


class PhoneBridgeTransport(BaseTransport):
    """One call on the owner's phone: either dial `dial` or answer `answer_call`."""

    dials_itself = True

    def __init__(
        self,
        phone: Telephony,
        params: TransportParams,
        *,
        dial: str | None = None,
        answer_call: str | None = None,
        address: str = "",
        source: str = "",
        sink: str = "",
        find_nodes=find_call_nodes,
    ):
        super().__init__()
        if bool(dial) == bool(answer_call):
            raise ValueError("give exactly one of dial= or answer_call=")
        self.phone = phone
        self.params = params
        self.dial_number = dial
        self.call_path = answer_call
        self.address = address
        self.source, self.sink = source, sink
        self._find_nodes = find_nodes
        self._input = _Input(self, params)
        self._output = _Output(self, params)
        self._unlisten = None
        self._connected = False
        self._ended = False
        self._hung_up = False
        for ev in ("on_client_connected", "on_client_disconnected", "on_dialout_error", "on_dialout_stopped"):
            self._register_event_handler(ev)

    def input(self) -> FrameProcessor:
        return self._input

    def output(self) -> FrameProcessor:
        return self._output

    def record_cmd(self, source: str, rate: int) -> list[str]:
        return ["parec", "-d", source, "--raw", "--format=s16le", f"--rate={rate}",
                "--channels=1", "--latency-msec=20"]

    def play_cmd(self, sink: str, rate: int) -> list[str]:
        return ["pacat", "-d", sink, "--raw", "--format=s16le", f"--rate={rate}",
                "--channels=1", "--latency-msec=40"]

    # ---- call lifecycle ----------------------------------------------------
    async def _begin(self) -> None:
        self._unlisten = self.phone.listen(self._on_phone_event)
        try:
            await self.phone.set_route_audio(True)
            if self.dial_number:
                self.call_path = await self.phone.dial(self.dial_number)
            else:
                await self.phone.answer(self.call_path)
        except Exception as e:  # noqa: BLE001 - any phone-side refusal ends the call cleanly
            logger.warning(f"Phone refused the call: {e}")
            self._ended = True
            await self._release()
            await self._call_event_handler("on_dialout_error", str(e))

    def _on_phone_event(self, ev: CallEvent) -> None:
        if ev.path == self.call_path:
            asyncio.get_running_loop().create_task(self._handle(ev))

    async def _handle(self, ev: CallEvent) -> None:
        if ev.state == "active" and not self._connected and not self._ended:
            self._connected = True
            try:
                src, sink = self.source, self.sink
                if not (src and sink):
                    found = await self._find_nodes(self.address)
                    src, sink = src or found[0], sink or found[1]
                await self._input.open_audio(src)
                await self._output.open_audio(sink)
            except Exception as e:  # noqa: BLE001 - no audio means no call: hang up and report
                logger.error(f"Call audio failed: {e}")
                await self.hangup()
                await self._call_event_handler("on_dialout_error", str(e))
                return
            await self._call_event_handler("on_client_connected", self.call_path)
        elif ev.state in ENDED and not self._ended:
            self._ended = True
            self._hung_up = True  # the other side (or the network) ended it
            await self._input.close_audio()
            await self._output.close_audio()
            await self._release()
            event = "on_client_disconnected" if self._connected else "on_dialout_stopped"
            await self._call_event_handler(event, ev.state)

    async def hangup(self) -> None:
        """Idempotent: end our call on the phone and hand audio back to the handset."""
        if self._hung_up:
            await self._release()
            return
        self._hung_up = True
        if self.call_path:
            try:
                await self.phone.hangup(self.call_path)
            except Exception as e:  # noqa: BLE001 - it may already be gone
                logger.debug(f"hangup: {e}")
        await self._release()

    async def _release(self) -> None:
        if self._unlisten:
            self._unlisten()
            self._unlisten = None
        try:
            await self.phone.set_route_audio(False)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"route audio back to phone: {e}")
