#!/usr/bin/env python3
"""DMX lights, through an Art-Net box on the network.

DMX has no "turn this on" message. A box is sent all 512 channel values of its
universe, again and again, and shows the latest. So this keeps the values, changes
them when a cue says so, and goes on sending them: often during a fade, once a
second otherwise, because some boxes go dark when nothing arrives.

A value stays until another cue changes it, also after Stop.
"""

import socket
import struct
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.logger import log_info, log_warning
from protocols.cue_scheduler import CueScheduler

ART_NET_PORT = 6454
CHANNELS = 512
EVERYBODY = "255.255.255.255"
FADE_STEP_SECONDS = 0.025
REPEAT_SECONDS = 1.0


def art_dmx(universe: int, sequence: int, values: bytes) -> bytes:
    """One ArtDmx packet (Art-Net 4, "ArtDmx")."""
    return (
        b"Art-Net\0"
        + struct.pack("<H", 0x5000)
        + struct.pack(">H", 14)  # protocol version
        + struct.pack("<BBH", sequence, 0, universe)
        + struct.pack(">H", len(values))
        + values
    )


class Universe:
    """The 512 values of one universe, and the fades that are changing them."""

    def __init__(self) -> None:
        self.values = [0.0] * CHANNELS
        self.fades: Dict[int, Tuple[float, float, float, float]] = {}  # index -> from, to, start, seconds
        self.sequence = 0
        self.sent_at = float("-inf")

    def change(self, channel: int, values: List[int], fade: float, now: float) -> None:
        self.settle(now)
        for index, value in enumerate(values, start=channel - 1):
            self.fades.pop(index, None)
            if fade > 0:
                self.fades[index] = (self.values[index], float(value), now, fade)
            else:
                self.values[index] = float(value)

    def settle(self, now: float) -> None:
        """Move every fade to where it is now."""
        for index, (start_value, end_value, start, seconds) in list(self.fades.items()):
            done = min(1.0, (now - start) / seconds)
            self.values[index] = start_value + (end_value - start_value) * done
            if done >= 1.0:
                del self.fades[index]

    def packet(self, number: int) -> bytes:
        self.sequence = self.sequence % 255 + 1  # 0 would mean "unordered"
        return art_dmx(number, self.sequence, bytes(round(value) for value in self.values))


class DmxOutput:
    """Sends DMX cues. The thread starts with the first one."""

    def __init__(self, port: int = ART_NET_PORT) -> None:
        self.port = port
        self._universes: Dict[Tuple[str, int], Universe] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._socket: Optional[socket.socket] = None
        self._failed: set = set()

    @staticmethod
    def _target(cue: Dict[str, Any]) -> Tuple[str, int]:
        return cue.get("host") or EVERYBODY, cue.get("universe", 0)

    def send_cue(self, cue: Dict[str, Any]) -> bool:
        """Apply one validated DMX cue. Returns whether the first packet left."""
        target = self._target(cue)
        now = time.monotonic()
        with self._lock:
            universe = self._universes.setdefault(target, Universe())
            universe.change(cue["channel"], cue["values"], cue.get("fade", 0), now)
            sent = self._send(target, universe, now)
        log_info(f"DMX: universe {target[1]} channel {cue['channel']} to {cue['values']} over {cue.get('fade', 0)} s", component="dmx")
        if not self._thread:
            self._thread = threading.Thread(target=self._repeat, daemon=True)
            self._thread.start()
        self._wake.set()
        return sent

    def forget_others(self, cues: Iterable[Dict[str, Any]]) -> None:
        """Stop sending to universes that no cue uses any more."""
        used = {self._target(cue) for cue in cues if cue.get("protocol") == "dmx"}
        with self._lock:
            self._universes = {target: universe for target, universe in self._universes.items() if target in used}

    def close(self) -> None:
        with self._lock:
            self._universes = {}
            if self._socket:
                self._socket.close()
                self._socket = None

    def _send(self, target: Tuple[str, int], universe: Universe, now: float) -> bool:
        host, number = target
        universe.settle(now)
        universe.sent_at = now
        try:
            if not self._socket:
                self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self._socket.sendto(universe.packet(number), (host, self.port))
            self._failed.discard(host)
            return True
        except OSError as exc:
            if host not in self._failed:
                self._failed.add(host)
                log_warning(f"DMX: {host} cannot be reached: {exc}", component="dmx")
            return False

    def _repeat(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                for target, universe in self._universes.items():
                    if universe.fades or now - universe.sent_at >= REPEAT_SECONDS:
                        self._send(target, universe, now)
                fading = any(universe.fades for universe in self._universes.values())
            self._wake.wait(FADE_STEP_SECONDS if fading else REPEAT_SECONDS)
            self._wake.clear()


class DmxScheduler(CueScheduler):
    def __init__(self, dmx_output: DmxOutput):
        super().__init__(dmx_output, "dmx")
