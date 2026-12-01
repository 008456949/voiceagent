"""The owner's phone as a call line: one call at a time, outbound or inbound."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger
from pipecat.transports.base_transport import TransportParams

from pa_voice.bridge.telephony import ENDED, CallEvent, DbusTelephony, Telephony
from pa_voice.bridge.transport import PhoneBridgeTransport
from pa_voice.config import BluetoothPhone

# Wideband (mSBC) Bluetooth calls are 16 kHz; narrowband ones are resampled.
SAMPLE_RATE = 16000


class PhoneLine:
    def __init__(self, cfg: BluetoothPhone, phone: Telephony | None = None):
        self.cfg = cfg
        self.phone = phone or DbusTelephony(cfg.backend, cfg.address)
        self._states: dict[str, str] = {}
        self._unwatch: Callable[[], None] | None = None

    async def available(self) -> bool:
        """Is the phone connected for calls right now?"""
        try:
            await self.phone.connect()
            return True
        except Exception as e:  # noqa: BLE001 - not connected, out of range, no service
            logger.info(f"Phone not available over Bluetooth: {e}")
            return False

    def transport(self, *, dial: str | None = None, answer_call: str | None = None) -> PhoneBridgeTransport:
        params = TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=SAMPLE_RATE,
            audio_out_sample_rate=SAMPLE_RATE,
        )
        return PhoneBridgeTransport(
            self.phone, params, dial=dial, answer_call=answer_call,
            address=self.cfg.address, source=self.cfg.source, sink=self.cfg.sink,
        )

    def watch_incoming(self, on_unanswered: Callable[[str, str], Awaitable[None]],
                       busy: Callable[[], bool]) -> None:
        """Answer calls the owner lets ring for `answer_after_seconds`.

        The phone rings as usual first, so the owner can always pick up
        themselves; the agent only takes the call if it is still ringing.
        """

        def on_event(ev: CallEvent) -> None:
            prev = self._states.get(ev.path)
            if ev.state in ENDED:
                self._states.pop(ev.path, None)
                return
            self._states[ev.path] = ev.state
            if ev.state == "incoming" and prev != "incoming":
                asyncio.get_running_loop().create_task(self._maybe_answer(ev, on_unanswered, busy))

        self._unwatch = self.phone.listen(on_event)

    async def _maybe_answer(self, ev: CallEvent, on_unanswered, busy) -> None:
        await asyncio.sleep(self.cfg.answer_after_seconds)
        if self._states.get(ev.path) != "incoming":
            return  # the owner answered, or the caller gave up
        if busy():
            logger.info("Incoming call while the agent is on another call; letting it go to voicemail")
            return
        await on_unanswered(ev.path, ev.number)
