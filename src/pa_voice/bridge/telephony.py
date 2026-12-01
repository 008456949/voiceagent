"""Call control for the user's own phone over Bluetooth hands-free (HFP).

The computer pairs with the phone like a car kit. The phone stays the phone:
its SIM, its number, its carrier. We only send it the same commands a car
sends (dial, answer, hang up, keypad tones) and carry the call audio.

Two open-source services speak HFP for us. Both expose oFono's D-Bus API
(`org.ofono.VoiceCallManager` / `org.ofono.VoiceCall`), so one client covers both:

- "pipewire" (default): PipeWire 1.4+ native backend. The Telephony service is
  on by default on the user session bus at org.pipewire.Telephony, and the call
  audio shows up as ordinary PipeWire source/sink nodes.
- "ofono": the classic oFono daemon (system bus, org.ofono) with its
  hfp_hf_bluez5 plugin, for distros still on PulseAudio + oFono.

We never touch calls we didn't place or answer, so the owner's own calls on
the same phone are left alone.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from loguru import logger

CALL_MANAGER = "org.ofono.VoiceCallManager"
CALL = "org.ofono.VoiceCall"
MANAGER = "org.ofono.Manager"
PW_AG_TRANSPORT = "org.pipewire.Telephony.AudioGatewayTransport1"


@dataclass(frozen=True)
class Backend:
    name: str
    service: str
    manager_path: str
    system_bus: bool


BACKENDS = {
    "pipewire": Backend("pipewire", "org.pipewire.Telephony", "/org/pipewire/Telephony", False),
    "ofono": Backend("ofono", "org.ofono", "/", True),
}

# oFono call states (also PipeWire's): dialing, alerting, incoming, waiting,
# active, held, disconnected. "removed" is ours: the call object went away.
ENDED = {"disconnected", "removed"}
DTMF_OK = re.compile(r"^[0-9*#A-D]+$")


@dataclass(frozen=True)
class CallEvent:
    path: str
    state: str
    number: str = ""


Listener = Callable[[CallEvent], None]


class TelephonyError(RuntimeError):
    pass


class Telephony(Protocol):
    """What the bridge needs from the phone. Real: DbusTelephony. Tests: a fake."""

    async def connect(self) -> None: ...
    async def dial(self, number: str) -> str: ...
    async def answer(self, call: str) -> None: ...
    async def hangup(self, call: str) -> None: ...
    async def send_tones(self, tones: str) -> None: ...
    async def set_route_audio(self, on: bool) -> None: ...
    def listen(self, fn: Listener) -> Callable[[], None]: ...


def _plain(v: Any) -> Any:
    return getattr(v, "value", v)


def _addr_key(s: str) -> str:
    return re.sub(r"[^0-9A-F]", "", s.upper())


class DbusTelephony:
    """oFono-compatible HFP client over D-Bus (dbus-fast, MIT)."""

    def __init__(self, backend: str = "pipewire", address: str = "", dial_timeout: float = 20.0):
        if backend not in BACKENDS:
            raise ValueError(f"unknown HFP backend {backend!r}; use one of {sorted(BACKENDS)}")
        self.backend = BACKENDS[backend]
        self.address = address
        self.dial_timeout = dial_timeout
        self.bus = None
        self.gateway: str | None = None
        self._listeners: list[Listener] = []
        self._numbers: dict[str, str] = {}

    # ---- D-Bus plumbing ----------------------------------------------------
    async def _call(self, path: str, interface: str, member: str, signature: str = "", body=()):
        from dbus_fast import Message, MessageType

        reply = await self.bus.call(
            Message(
                destination=self.backend.service,
                path=path,
                interface=interface,
                member=member,
                signature=signature,
                body=list(body),
            )
        )
        if reply.message_type == MessageType.ERROR:
            raise TelephonyError(f"{member} failed: {reply.error_name}: {reply.body}")
        return reply.body

    async def connect(self) -> None:
        from dbus_fast import BusType, Message
        from dbus_fast.aio import MessageBus

        if self.bus is not None:
            self.gateway = await self._find_gateway()  # the phone may have reconnected
            return
        bus_type = BusType.SYSTEM if self.backend.system_bus else BusType.SESSION
        self.bus = await MessageBus(bus_type=bus_type).connect()
        self.bus.add_message_handler(self._on_message)
        await self.bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[f"type='signal',sender='{self.backend.service}'"],
            )
        )
        self.gateway = await self._find_gateway()
        logger.info(f"HFP: using phone {self.gateway} via {self.backend.name}")

    async def _find_gateway(self) -> str:
        (modems,) = await self._call(self.backend.manager_path, MANAGER, "GetModems")
        if not modems:
            raise TelephonyError(
                "No phone connected over Bluetooth hands-free. Pair the phone, connect it, "
                "and check `busctl --user tree org.pipewire.Telephony`."
            )
        want = _addr_key(self.address)
        if want:
            for path, props in modems:
                # PipeWire: "Address" property. oFono HFP modems: the address is in
                # the path (/hfp/org/bluez/hci0/dev_AA_BB_...) and in "Serial".
                ids = [path.rsplit("dev_", 1)[-1], *(str(_plain(props.get(k, ""))) for k in ("Address", "Serial"))]
                if any(_addr_key(i) == want for i in ids):
                    return await self._ready(path, props)
            raise TelephonyError(f"Phone {self.address} is paired but not connected for calls.")
        if len(modems) > 1:
            raise TelephonyError("More than one phone connected; set [bluetooth] address.")
        return await self._ready(*modems[0])

    async def _ready(self, path: str, props: dict) -> str:
        if self.backend.name == "ofono" and _plain(props.get("Powered", True)) is False:
            from dbus_fast import Variant

            await self._call(path, "org.ofono.Modem", "SetProperty", "sv", ["Powered", Variant("b", True)])
        return path

    def _on_message(self, msg) -> None:
        member, body = msg.member, msg.body
        if msg.interface == CALL_MANAGER and member == "CallAdded":
            path, props = body
            number = str(_plain(props.get("LineIdentification", "")))
            self._numbers[path] = number
            self._emit(CallEvent(path, str(_plain(props.get("State", ""))), number))
        elif msg.interface == CALL_MANAGER and member == "CallRemoved":
            self._emit(CallEvent(body[0], "removed", self._numbers.pop(body[0], "")))
        elif msg.interface == CALL and member == "PropertyChanged" and body[0] == "State":
            self._emit(CallEvent(msg.path, str(_plain(body[1])), self._numbers.get(msg.path, "")))

    def _emit(self, ev: CallEvent) -> None:
        for fn in list(self._listeners):
            try:
                fn(ev)
            except Exception:  # noqa: BLE001 - one bad listener must not stop the others
                logger.exception("HFP listener failed")

    def listen(self, fn: Listener) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    # ---- call control ------------------------------------------------------
    async def dial(self, number: str) -> str:
        if not re.fullmatch(r"\+?[0-9]{3,20}", number):
            raise TelephonyError("refusing to dial a malformed number")
        loop = asyncio.get_running_loop()
        added: asyncio.Future[str] = loop.create_future()

        def on_added(ev: CallEvent) -> None:
            if ev.state in ("dialing", "alerting") and not added.done():
                added.set_result(ev.path)

        stop = self.listen(on_added)
        try:
            # oFono signature: Dial(number, hide_callerid). "disabled" = always show
            # the caller ID, which the safety spec requires.
            body = await self._call(self.gateway, CALL_MANAGER, "Dial", "ss", [number, "disabled"])
            if body and isinstance(body[0], str) and body[0].startswith("/"):
                return body[0]
            return await asyncio.wait_for(added, self.dial_timeout)
        finally:
            stop()

    async def answer(self, call: str) -> None:
        await self._call(call, CALL, "Answer")

    async def hangup(self, call: str) -> None:
        await self._call(call, CALL, "Hangup")

    async def send_tones(self, tones: str) -> None:
        if not DTMF_OK.match(tones):
            raise TelephonyError("invalid DTMF")
        await self._call(self.gateway, CALL_MANAGER, "SendTones", "s", [tones])

    async def set_route_audio(self, on: bool) -> None:
        """PipeWire only: take the call audio (on) or leave it on the phone (off).

        Off between agent calls means the owner's own calls stay on the handset.
        """
        if self.backend.name != "pipewire":
            return
        from dbus_fast import Variant

        await self._call(
            self.gateway,
            "org.freedesktop.DBus.Properties",
            "Set",
            "ssv",
            [PW_AG_TRANSPORT, "RejectSCO", Variant("b", not on)],
        )
