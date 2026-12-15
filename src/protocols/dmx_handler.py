#!/usr/bin/env python3
"""DMX lights, through a USB DMX box (ENTTEC DMX USB Pro) or Art-Net on the network.

DMX has no "turn this on" message. A box is sent all 512 channel values of its
universe, again and again, and shows the latest. So this keeps the values, changes
them when a cue says so, and goes on sending them: often during a fade, once a
second otherwise, because some boxes go dark when nothing arrives.

A value stays until another cue changes it, also after Stop.
"""

import errno
import glob
import os
import socket
import struct
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

try:
    import serial
except ImportError:
    serial = None

from core.logger import log_info, log_warning
from protocols.cue_scheduler import CueScheduler

ART_NET_PORT = 6454
CHANNELS = 512
EVERYBODY = "255.255.255.255"
FADE_STEP_SECONDS = 0.025
REPEAT_SECONDS = 1.0

ENTTEC_START = 0x7E
ENTTEC_END = 0xE7
ENTTEC_LABEL_SEND_DMX = 0x06
ENTTEC_BAUD = 57600
SERIAL_BY_ID_GLOB = "/dev/serial/by-id/*"

_SERIAL_ERRORS = (OSError, serial.SerialException) if serial is not None else (OSError,)


def _is_enttec_pro_name(name: str) -> bool:
    """Whether a /dev/serial/by-id entry looks like an ENTTEC DMX USB Pro compatible box."""
    lower = name.lower()
    if any(token in lower for token in ("dmx_usb_pro", "dmxusbpro", "dmxking", "ultradmx")):
        return True
    return "enttec" in lower and "open" not in lower


def find_usb_dmx_port() -> Optional[str]:
    """Return the /dev/serial/by-id path of a plugged-in USB DMX Pro box, or None."""
    for path in sorted(glob.glob(SERIAL_BY_ID_GLOB)):
        if _is_enttec_pro_name(os.path.basename(path)):
            return path
    return None


def usb_dmx_device_paths() -> Set[str]:
    """Resolved tty device paths (e.g. /dev/ttyUSB0) owned by USB DMX boxes."""
    return {
        os.path.realpath(path)
        for path in glob.glob(SERIAL_BY_ID_GLOB)
        if _is_enttec_pro_name(os.path.basename(path))
    }


def _is_permission_error(exc: BaseException) -> bool:
    return (
        isinstance(exc, PermissionError)
        or isinstance(exc.__cause__, PermissionError)
        or getattr(exc, "errno", None) == errno.EACCES
        or "permission denied" in str(exc).lower()
    )


def enttec_pro_dmx(values: bytes) -> bytes:
    """One ENTTEC DMX USB Pro "Output Only Send DMX Packet Request" (label 6) frame."""
    payload = b"\x00" + values
    return (
        struct.pack("<BBH", ENTTEC_START, ENTTEC_LABEL_SEND_DMX, len(payload))
        + payload
        + bytes([ENTTEC_END])
    )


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

    def frame(self) -> bytes:
        return bytes(round(value) for value in self.values)

    def packet(self, number: int) -> bytes:
        self.sequence = self.sequence % 255 + 1  # 0 would mean "unordered"
        return art_dmx(number, self.sequence, self.frame())


class DmxOutput:
    """Sends DMX cues. The thread starts with the first one."""

    def __init__(self, port: int = ART_NET_PORT, open_serial: Optional[Callable[..., Any]] = None) -> None:
        self.port = port
        self._universes: Dict[Tuple[str, int], Universe] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._socket: Optional[socket.socket] = None
        self._serial: Any = None
        self._serial_port: Optional[str] = None
        self._open_serial = open_serial
        self._failed: set = set()
        self.last_error: str = ""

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

    def _close_serial(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            except _SERIAL_ERRORS:
                pass
            self._serial = None
        self._serial_port = None

    def close(self) -> None:
        with self._lock:
            self._universes = {}
            if self._socket:
                self._socket.close()
                self._socket = None
            self._close_serial()

    def _send_usb(self, frame: bytes) -> Optional[bool]:
        """Write to a plugged-in USB DMX Pro box, or return None if none is present."""
        port = self._serial_port or find_usb_dmx_port()
        if not port:
            return None
        if self._serial is None:
            if self._open_serial is None and serial is None:
                if "pyserial" not in self._failed:
                    self._failed.add("pyserial")
                    log_warning("DMX: pyserial is not installed; cannot open USB DMX box", component="dmx")
                self.last_error = "pyserial is not installed on this screen"
                return False
        try:
            if self._serial is None:
                opener = self._open_serial or serial.Serial
                self._serial = opener(port, ENTTEC_BAUD, timeout=0.5, write_timeout=0.5)
                self._serial_port = port
            self._serial.write(enttec_pro_dmx(frame))
            self._failed.discard(port)
            self.last_error = ""
            return True
        except _SERIAL_ERRORS as exc:
            self._close_serial()
            if _is_permission_error(exc):
                message = f"The USB DMX box ({port}) cannot be opened: permission denied. Add this user to the dialout group."
            else:
                message = f"The USB DMX box cannot be reached: {exc}"
            if port not in self._failed:
                self._failed.add(port)
                log_warning(f"DMX: {message}", component="dmx")
            self.last_error = message
            return False

    def _send(self, target: Tuple[str, int], universe: Universe, now: float) -> bool:
        host, number = target
        universe.settle(now)
        universe.sent_at = now
        frame = universe.frame()
        usb_result = self._send_usb(frame) if target == (EVERYBODY, 0) else None
        universe.sequence = universe.sequence % 255 + 1  # 0 would mean "unordered"
        try:
            if not self._socket:
                self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self._socket.sendto(art_dmx(number, universe.sequence, frame), (host, self.port))
            self._failed.discard(host)
            udp_ok = True
        except OSError as exc:
            if host not in self._failed:
                self._failed.add(host)
                log_warning(f"DMX: {host} cannot be reached: {exc}", component="dmx")
            udp_ok = False
        if usb_result is not None:
            return usb_result
        self.last_error = "" if udp_ok else "The light box cannot be reached"
        return udp_ok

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
