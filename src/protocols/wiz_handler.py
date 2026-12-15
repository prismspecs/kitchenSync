#!/usr/bin/env python3
"""WiZ smart bulbs (Bulbs layers), over the local network.

A WiZ bulb takes one small JSON message in a UDP packet and answers it. It has no
fade time of its own: a message sets the colour, white or scene at once. So a fade
is sent as many small steps, a new look every 50 ms, and the last step is the exact
target. Nothing is stored about where a bulb is: bulbs are named by their MAC
address, and found by broadcasting, because a router can hand out a new address.

A look stays until another cue changes it, also after Stop.
"""

import json
import math
import re
import socket
import subprocess
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.logger import log_info, log_warning
from protocols.cue_scheduler import CueScheduler

WIZ_PORT = 38899
# 20 steps a second were watched on real bulbs on 2026-12-15 and looked smooth.
FADE_STEP_SECONDS = 0.05
FIND_EVERY_SECONDS = 30
ANSWER_SECONDS = 1.0
LOOK_FOR_SECONDS = 1.0  # a find that precedes sending or blinking
BLINK_SECONDS = 0.35
EVERYBODY = "255.255.255.255"
REMEMBER_PACKETS = 1024

# What a bulb shows: ("color", (r, g, b), brightness), ("white", kelvin, brightness)
# or ("scene", scene number, brightness). Brightness runs from 0 (off) to 100.
Look = Tuple[str, Any, float]
Fade = Tuple[Look, Look, float, float]  # from, to, start, seconds


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def short_name(mac: str) -> str:
    return f"Bulb {mac[-4:].upper()}"


def is_off(look: Look) -> bool:
    kind, value, brightness = look
    return brightness <= 0 or (kind == "color" and tuple(value) == (0, 0, 0))


def kelvin_to_rgb(kelvin: float) -> Tuple[int, int, int]:
    """The colour of a white, by Tanner Helland's approximation."""
    t = clamp(kelvin, 1000, 40000) / 100
    red = 255 if t <= 66 else 329.698727446 * (t - 60) ** -0.1332047592
    green = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * (t - 60) ** -0.0755148492
    blue = 255 if t >= 66 else 0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307
    return round(clamp(red, 0, 255)), round(clamp(green, 0, 255)), round(clamp(blue, 0, 255))


def look_from_cue(cue: Dict[str, Any]) -> Look:
    brightness = cue.get("brightness", 100)
    if "color" in cue:
        text = cue["color"].lstrip("#")
        return "color", (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)), brightness
    if "white" in cue:
        return "white", cue["white"], brightness
    return "scene", cue["scene"], brightness


def look_from_pilot(result: Dict[str, Any]) -> Look:
    """What a bulb says it shows, from a getPilot answer."""
    if result.get("sceneId", 0) > 0:  # some scenes report a colour as well
        kind, value = "scene", result["sceneId"]
    elif "r" in result:
        kind, value = "color", (result.get("r", 0), result.get("g", 0), result.get("b", 0))
    else:
        kind, value = "white", result.get("temp", 2700)
    brightness = result.get("dimming", 100) if result.get("state") else 0
    return kind, value, brightness


def params_for(look: Look, sent: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The setPilot parameters that show a look. The bulbs' lowest brightness is 10.

    A bulb that already shows the scene gets only the brightness: sending the
    scene again may restart its animation."""
    kind, value, brightness = look
    if is_off(look):
        return {"state": False}
    dimming = int(clamp(round(brightness), 10, 100))
    if kind == "scene" and sent and sent.get("state") and sent.get("sceneId") == value:
        return {"dimming": dimming}
    params: Dict[str, Any] = {"state": True, "dimming": dimming}
    if kind == "color":
        params.update(r=value[0], g=value[1], b=value[2])
    elif kind == "white":
        params["temp"] = value
    else:
        params["sceneId"] = value
    return params


def blend(start: Look, end: Look, fraction: float) -> Look:
    """The look part-way from one look to another."""
    before = 0 if is_off(start) else start[2]
    after = 0 if is_off(end) else end[2]
    brightness = before + (after - before) * fraction
    if fraction < 1 and (before or after):
        brightness = max(1.0, brightness)  # 0 would mean off, in the middle of a fade
    if is_off(start):
        return end[0], end[1], brightness  # from off, the colour is the target's
    if is_off(end):
        return start[0], start[1], brightness  # to off, it stays the old one
    (kind_a, value_a, _), (kind_b, value_b, _) = start, end
    if "scene" in (kind_a, kind_b):
        # A scene cannot be mixed with anything. Only its brightness fades.
        return (kind_a, value_a, brightness) if start[:2] == end[:2] else (kind_b, value_b, brightness)
    if kind_a == kind_b == "white":
        return "white", round(value_a + (value_b - value_a) * fraction), brightness
    rgb_a = value_a if kind_a == "color" else kelvin_to_rgb(value_a)
    rgb_b = value_b if kind_b == "color" else kelvin_to_rgb(value_b)
    return "color", tuple(round(a + (b - a) * fraction) for a, b in zip(rgb_a, rgb_b)), brightness


def describe(look: Look) -> str:
    kind, value, brightness = look
    shown = "#%02x%02x%02x" % tuple(value) if kind == "color" else f"{value} K" if kind == "white" else f"scene {value}"
    return f"{shown} at {brightness}%"


def local_broadcast_addresses() -> List[str]:
    """255.255.255.255, and the broadcast address of every network this computer is on.
    Some routers and systems only pass the second kind."""
    found = [EVERYBODY]
    try:
        output = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True, timeout=2).stdout
        found += re.findall(r"\bbrd (\d+\.\d+\.\d+\.\d+)", output)
    except (OSError, subprocess.SubprocessError):
        pass
    return list(dict.fromkeys(found))


class Bulb:
    """What is known about one bulb."""

    def __init__(self, mac: str) -> None:
        self.mac = mac
        self.host: Optional[str] = None
        self.look: Optional[Look] = None
        self.fade: Optional[Fade] = None
        self.pending: Optional[Tuple[Look, float]] = None  # a look and its fade, waiting for the address
        self.sent: Dict[str, Any] = {}
        self.model = ""
        self.on = False
        self.seen = float("-inf")  # when it last answered
        self.read_at = float("-inf")  # when a getPilot of it last arrived
        self.reading: Optional[Look] = None  # what that getPilot said


class WizOutput:
    """Sends Bulbs cues. The threads start with the first use."""

    def __init__(self, port: int = WIZ_PORT, broadcast_addresses: Optional[List[str]] = None) -> None:
        self.port = port
        self.broadcast_addresses = broadcast_addresses
        self._bulbs: Dict[str, Bulb] = {}
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)  # told when a bulb answers
        self._start_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop: Optional[threading.Event] = None
        self._socket: Optional[socket.socket] = None
        self._number = 0
        self._ids: "OrderedDict[int, str]" = OrderedDict()  # packet id -> mac
        self._answers: "OrderedDict[int, bool]" = OrderedDict()  # packet id -> whether it was accepted
        self._probe_wanted = False
        self._warned: set = set()

    # ---------- threads and socket ----------

    def _start(self) -> socket.socket:
        with self._start_lock:
            if self._socket:
                return self._socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", 0))
            sock.settimeout(0.5)
            stop = threading.Event()
            self._socket, self._stop = sock, stop
            threading.Thread(target=self._receive, args=(sock, stop), daemon=True).start()
            threading.Thread(target=self._fade, args=(stop,), daemon=True).start()
            return sock

    def close(self) -> None:
        with self._start_lock:
            if self._stop:
                self._stop.set()
            if self._socket:
                self._socket.close()
            self._socket = self._stop = None
        with self._lock:
            self._bulbs = {}
        self._wake.set()

    # ---------- sending ----------

    def _packet(self, mac: str, method: str, params: Dict[str, Any]) -> Tuple[int, bytes]:
        self._number += 1
        self._ids[self._number] = mac
        while len(self._ids) > REMEMBER_PACKETS:
            self._ids.popitem(last=False)
        return self._number, json.dumps({"id": self._number, "method": method, "params": params}).encode()

    def _send_to(self, bulb: Bulb, method: str, params: Dict[str, Any]) -> Optional[int]:
        """Send to one bulb, with the lock held. The packet id, or None if it did not leave."""
        number, packet = self._packet(bulb.mac, method, params)
        try:
            self._start().sendto(packet, (bulb.host, self.port))
            self._warned.discard((bulb.mac, "unreachable"))
            return number
        except OSError as exc:
            self._warn(bulb.mac, "unreachable", f"{short_name(bulb.mac)} cannot be reached: {exc}")
            return None

    def _warn(self, mac: str, why: str, text: str) -> None:
        if (mac, why) not in self._warned:
            self._warned.add((mac, why))
            log_warning(f"WIZ: {text}", component="wiz")

    def _transmit(self, bulb: Bulb, look: Look, force: bool = False) -> Tuple[bool, Optional[int]]:
        """Show a look on a bulb. Whether it went well, and the packet id (None if nothing was needed)."""
        params = params_for(look, bulb.sent)
        if not force and all(bulb.sent.get(key) == value for key, value in params.items()):
            return True, None
        number = self._send_to(bulb, "setPilot", params)
        if number is None:
            return False, None
        if "state" in params:
            bulb.sent = dict(params)
        else:
            bulb.sent.update(params)
        return True, number

    def _probe(self) -> None:
        """Ask every bulb on the network to say who it is. The answers go to the receiver."""
        addresses = self.broadcast_addresses
        if addresses is None:
            addresses = local_broadcast_addresses()
        sock = self._start()
        for method in ("getPilot", "getSystemConfig"):
            with self._lock:
                _, packet = self._packet("", method, {})
            for address in addresses:
                try:
                    sock.sendto(packet, (address, self.port))
                except OSError:
                    pass

    def _begin(self, bulb: Bulb, look: Look, seconds: float, now: float) -> Tuple[bool, Optional[int]]:
        """Start a fade, or jump, with the lock held. The first packet leaves here."""
        bulb.pending = None
        if seconds > 0 and bulb.look is not None:
            bulb.fade = (bulb.look, look, now, seconds)
            return self._step(bulb, now, force=True)
        bulb.fade = None
        bulb.look = look
        return self._transmit(bulb, look, force=True)

    def _step(self, bulb: Bulb, now: float, force: bool = False) -> Tuple[bool, Optional[int]]:
        start, end, began, seconds = bulb.fade  # type: ignore[misc]
        fraction = clamp((now - began) / seconds, 0.0, 1.0)
        if fraction >= 1:
            bulb.fade = None
            look = end
        else:
            look = blend(start, end, fraction)
        bulb.look = look
        return self._transmit(bulb, look, force=force)

    def _targets(self, cue: Dict[str, Any]) -> List[Bulb]:
        """The bulbs a cue is for, with the lock held. Named ones are made up if they are not known yet."""
        macs = cue.get("bulbs") or []
        if macs:
            return [self._bulbs.setdefault(mac, Bulb(mac)) for mac in macs]
        return sorted((bulb for bulb in self._bulbs.values() if bulb.host), key=lambda bulb: bulb.mac)

    def _send_cue(self, cue: Dict[str, Any]) -> Tuple[bool, Dict[int, str], List[Bulb]]:
        look = look_from_cue(cue)
        seconds = cue.get("fade", 0)
        now = time.monotonic()
        everything_left, ids, unknown = True, {}, False
        with self._lock:
            targets = self._targets(cue)
            for bulb in targets:
                if not bulb.host:
                    bulb.pending = (look, seconds)
                    unknown = True
                    continue
                ok, number = self._begin(bulb, look, seconds, now)
                everything_left = everything_left and ok
                if number is not None:
                    ids[number] = bulb.mac
            if unknown or not targets:
                self._probe_wanted = True
        log_info(f"WIZ: {len(targets)} bulbs to {describe(look)} over {seconds} s", component="wiz")
        self._start()
        self._wake.set()
        return everything_left, ids, targets

    def send_cue(self, cue: Dict[str, Any]) -> bool:
        """Apply one validated Bulbs cue. Returns whether every packet that could be sent left.

        It never waits for a bulb: a bulb that is not found yet gets the look as
        soon as it answers."""
        return self._send_cue(cue)[0]

    def prepare(self, cues: Iterable[Dict[str, Any]]) -> None:
        """At Play: look for the bulbs, so that their address and look are known by the first cue."""
        if any(cue.get("protocol") == "wiz" for cue in cues):
            self._start()
            with self._lock:
                self._probe_wanted = True
            self._wake.set()

    # ---------- finding ----------

    def find(self, seconds: float = 1.2) -> List[Dict[str, Any]]:
        """Broadcast, wait, and list the bulbs that answered."""
        self._start()
        began = time.monotonic()
        self._probe()
        time.sleep(seconds)
        with self._lock:
            return [
                {"mac": bulb.mac, "host": bulb.host, "model": bulb.model, "on": bulb.on}
                for bulb in sorted(self._bulbs.values(), key=lambda bulb: bulb.mac)
                if bulb.host and bulb.seen >= began
            ]

    def _known(self, macs: List[str]) -> bool:
        with self._lock:
            if macs:
                return all(mac in self._bulbs and self._bulbs[mac].host for mac in macs)
            return any(bulb.host for bulb in self._bulbs.values())

    def try_cue(self, cue: Dict[str, Any]) -> Tuple[List[str], List[str], bool]:
        """For "Try it now": send, and wait for the answers. Returns the MACs that
        answered, the MACs that did not, and whether a bulb refused."""
        macs = cue.get("bulbs") or []
        if not self._known(macs):
            self.find(LOOK_FOR_SECONDS)
        _, ids, targets = self._send_cue(cue)
        with self._changed:
            self._changed.wait_for(lambda: all(number in self._answers for number in ids), timeout=ANSWER_SECONDS)
            replies = {number: self._answers.get(number) for number in ids}
        answered = {ids[number] for number, accepted in replies.items() if accepted}
        refused = {ids[number] for number, accepted in replies.items() if accepted is False}
        silent = [bulb.mac for bulb in targets if bulb.mac not in answered and bulb.mac not in refused]
        # A bulb whose look did not need sending (it was there already) has no packet to wait for.
        return sorted(answered), sorted(silent), bool(refused)

    def blink(self, mac: str) -> bool:
        """Off, on again in its own look, off, on again, so that a person sees which bulb it is.
        Returns whether the bulb answered."""
        if not self._known([mac]):
            self.find(LOOK_FOR_SECONDS)
        began = time.monotonic()
        with self._lock:
            bulb = self._bulbs.get(mac)
            if not bulb or not bulb.host:
                return False
            self._send_to(bulb, "getPilot", {})
            self._changed.wait_for(lambda: bulb.read_at >= began, timeout=ANSWER_SECONDS)
            heard = bulb.read_at >= began
            look = bulb.reading if heard else bulb.look
            if look is None:
                return False
            bulb.fade = None
        kind, value, _ = look
        if kind == "color" and not any(value):
            kind, value = "white", 2700
        dark, flash = (kind, value, 0), (kind, value, look[2] if not is_off(look) else 100)
        ids = []
        for shown in (dark, flash, dark, flash, look):  # a bulb that was off ends off
            with self._lock:
                bulb.look = shown
                ids.append(self._transmit(bulb, shown, force=shown is not look)[1])
            time.sleep(BLINK_SECONDS if shown is not look else 0)
        with self._lock:
            return heard or any(self._answers.get(number) for number in ids if number)

    # ---------- threads ----------

    def _receive(self, sock: socket.socket, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                data, address = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                message = json.loads(data.decode("utf-8"))
                if isinstance(message, dict):
                    self._learn(message, address[0])
            except (ValueError, UnicodeDecodeError):
                continue

    def _learn(self, message: Dict[str, Any], host: str) -> None:
        now = time.monotonic()
        result = message.get("result")
        result = result if isinstance(result, dict) else {}
        with self._changed:
            number = message.get("id")
            if message.get("method") == "setPilot" and isinstance(number, int):
                accepted = "error" not in message and bool(result.get("success", True))
                self._answers[number] = accepted
                while len(self._answers) > REMEMBER_PACKETS:
                    self._answers.popitem(last=False)
                mac = self._ids.get(number)
                if mac and accepted:
                    self._warned.discard((mac, "refuses"))
                elif mac:
                    self._warn(mac, "refuses", f"{short_name(mac)} refuses commands. In the WiZ app, open Settings, "
                               "Security, and choose Allow all controls")
            mac = result.get("mac")
            if isinstance(mac, str):
                mac = mac.lower().replace(":", "").replace("-", "")
                bulb = self._bulbs.setdefault(mac, Bulb(mac))
                bulb.host, bulb.seen = host, now
                if message.get("method") == "getSystemConfig":
                    bulb.model = str(result.get("moduleName", ""))
                if message.get("method") == "getPilot":
                    bulb.on, bulb.read_at = bool(result.get("state")), now
                    bulb.reading = look_from_pilot(result)
                    if not bulb.fade and not bulb.pending:
                        bulb.look = bulb.reading
                if bulb.pending:
                    look, seconds = bulb.pending
                    if message.get("method") == "getPilot":
                        bulb.look = bulb.reading
                    self._begin(bulb, look, seconds, now)
                    self._wake.set()
            self._changed.notify_all()

    def _fade(self, stop: threading.Event) -> None:
        last_find = time.monotonic()
        while not stop.is_set():
            with self._lock:
                now = time.monotonic()
                for bulb in self._bulbs.values():
                    if bulb.fade and bulb.host:
                        self._step(bulb, now)
                fading = any(bulb.fade for bulb in self._bulbs.values())
                find = self._probe_wanted or now - last_find >= FIND_EVERY_SECONDS
                self._probe_wanted = False
            if find:
                last_find = now
                self._probe()
            self._wake.wait(FADE_STEP_SECONDS if fading else 1.0)
            self._wake.clear()


class WizScheduler(CueScheduler):
    def __init__(self, wiz_output: WizOutput):
        super().__init__(wiz_output, "wiz")
