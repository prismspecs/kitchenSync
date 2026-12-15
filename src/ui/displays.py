#!/usr/bin/env python3
"""
The displays plugged into one computer: what they are, how they are arranged,
and which film belongs on which.

Two modes (`display_mode`):
  mirror    every display shows the same picture
  separate  every display has its own place on the desktop and its own film

With a film each, `display_loop` says what happens when they differ in length:
  together  all start over when the main film ends; a shorter one goes black until
            then, a longer one is cut
  alone     each repeats on its own

screen_keeper.py arranges the displays, the player puts its windows on them. They
share no state: the player follows whatever arrangement it finds.

`xrandr --current` only asks X what it knows, about 3 ms. Plain `xrandr` probes
the hardware and can make a playing film stutter.
"""

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from video.file_manager import is_film_name, is_subtitle_name

MIRROR, SEPARATE = "mirror", "separate"
TOGETHER, ALONE = "together", "alone"

Size = Tuple[int, int]


@dataclass
class Output:
    """One video connector as xrandr lists it. Sizes are as people see them: for
    a display turned to portrait, height is the larger number."""
    name: str
    connected: bool
    size: Optional[Size] = None  # as shown on the desktop, None: switched off
    position: Tuple[int, int] = (0, 0)
    modes: List[Size] = field(default_factory=list)
    preferred: Optional[Size] = None
    mode: Optional[Size] = None  # the signal it gets
    model: str = ""
    turned: bool = False  # to portrait

    @property
    def lit(self) -> bool:
        return self.size is not None


def owns_the_display() -> bool:
    """True on a kSync node, False on somebody's desktop computer, where
    changing the wallpaper or the display layout would be rude."""
    return bool(os.environ.get("DISPLAY")) and not any(
        os.environ.get(name) for name in ("WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP")
    )


def display_mode(value: object) -> str:
    return SEPARATE if str(value or "").strip().lower() == SEPARATE else MIRROR


def display_loop(value: object) -> str:
    return ALONE if str(value or "").strip().lower() == ALONE else TOGETHER


def monitor_name(edid: bytes) -> str:
    """The name a monitor gives itself, or "" if it does not."""
    for start in (54, 72, 90, 108):
        block = edid[start:start + 18]
        if block[:5] == b"\0\0\0\xfc\0":
            text = block[5:].split(b"\n")[0].decode("ascii", errors="ignore")
            return "".join(char for char in text if char.isprintable()).strip()
    return ""


def parse_outputs(text: str) -> List[Output]:
    """Read the output of `xrandr`, with or without --prop."""
    outputs: List[Output] = []
    edid: Optional[str] = None

    def finish_edid() -> None:
        nonlocal edid
        if edid and outputs:
            try:
                outputs[-1].model = monitor_name(bytes.fromhex(edid))
            except ValueError:
                pass
        edid = None

    for line in text.splitlines():
        if edid is not None:
            if re.fullmatch(r"\s+[0-9a-f]{32}", line):
                edid += line.strip()
                continue
            finish_edid()
        head = re.match(r"(\S+) (connected|disconnected)\b([^(]*)", line)
        if head:
            turned = bool(re.search(r"\+\d+ (left|right)\b", head.group(3)))
            output = Output(head.group(1), head.group(2) == "connected", turned=turned)
            place = re.search(r"(\d+)x(\d+)\+(\d+)\+(\d+)", head.group(3))
            if place:
                width, height, x, y = map(int, place.groups())
                output.size, output.position = (width, height), (x, y)
                # Unless the list below says otherwise. It may use names of its
                # own, such as 1920x1080i.
                output.mode = output.size
            outputs.append(output)
            continue
        if re.match(r"\s+EDID:\s*$", line):
            edid = ""
            continue
        mode = re.match(r"\s+(\d+)x(\d+)\s+(\d.*)$", line)
        if mode and outputs:
            size = (int(mode.group(1)), int(mode.group(2)))
            if outputs[-1].turned:
                size = size[::-1]
            if size not in outputs[-1].modes:
                outputs[-1].modes.append(size)
            if "+" in mode.group(3) and outputs[-1].preferred is None:
                outputs[-1].preferred = size
            if "*" in mode.group(3):
                outputs[-1].mode = size
    finish_edid()
    return outputs


def read_outputs(probe: bool = False, with_names: bool = False) -> List[Output]:
    """Ask X for its outputs. Raises OSError or subprocess.SubprocessError."""
    command = ["xrandr"] + ([] if probe else ["--current"]) + (["--prop"] if with_names else [])
    listing = subprocess.run(command, capture_output=True, text=True, timeout=15, check=True)
    return parse_outputs(listing.stdout)


# ---------- Arranging ----------

def _best_size(output: Output) -> Optional[Size]:
    return output.preferred or (output.modes[0] if output.modes else None)


def _area(size: Size) -> int:
    return size[0] * size[1]


def _shared_size(outputs: List[Output]) -> Optional[Size]:
    """The size every display can show. One that is some display's own size comes
    first: it looks right at least there, and a film rarely fits the others."""
    if not outputs:
        return None
    shared = set(outputs[0].modes).intersection(*(output.modes for output in outputs[1:]))
    if not shared:
        return None
    own = {output.preferred for output in outputs}
    return max(shared, key=lambda size: (size in own, _area(size)))


def arrange(outputs: List[Output], mode: str) -> List[List[str]]:
    """Return what xrandr has to change to get the displays into the given mode,
    one list of arguments per display. Empty if all is well: every change makes a
    display go black for a moment.

    A display that is alone and lit keeps its resolution, whoever chose it."""
    connected = [output for output in outputs if output.connected and _best_size(output)]
    if display_mode(mode) == MIRROR:
        return _mirror(connected)
    return _separate(connected, [o for o in outputs if o.lit and o not in connected])


def _change(output: Output, mode: Size, x: int = 0, shown: Optional[Size] = None) -> List[str]:
    scale = ["--scale-from", "%dx%d" % shown] if shown and shown != mode else ["--scale", "1x1"]
    signal = mode[::-1] if output.turned else mode
    return ["--output", output.name, "--mode", "%dx%d" % signal, "--pos", f"{x}x0", *scale]


def _mirror(connected: List[Output]) -> List[List[str]]:
    if len(connected) == 1 and _is_plain(connected[0]) and connected[0].position == (0, 0):
        return []
    size = _shared_size(connected)
    changes = []
    for output in connected:
        own = size or _best_size(output)
        # Nothing in common: show the first display's picture, scaled.
        shown = size or _best_size(connected[0])
        if (output.mode, output.size, output.position) != (own, shown, (0, 0)):
            changes.append(_change(output, own, shown=shown))
    return changes


def _is_plain(output: Output) -> bool:
    """Lit, and shown pixel for pixel."""
    return output.lit and output.size == output.mode


def _separate(connected: List[Output], gone: List[Output]) -> List[List[str]]:
    # A display that is already alone in its place stays there, so that plugging
    # in one does not disturb the others. A TV that has been switched off keeps
    # its place too, for when it returns.
    taken = list(gone)
    changes = []
    waiting = []
    for output in connected:
        right_size = len(connected) == 1 or output.mode == _best_size(output)
        if _is_plain(output) and right_size and not any(overlap(output, other) for other in taken):
            taken.append(output)
        else:
            waiting.append(output)
    right_edge = max((o.position[0] + o.size[0] for o in taken), default=0)
    for output in waiting:
        size = _best_size(output)
        changes.append(_change(output, size, right_edge))
        right_edge += size[0]
    return changes


def overlap(a: Output, b: Output) -> bool:
    """True if two lit displays show the same part of the desktop."""
    (ax, ay), (aw, ah) = a.position, a.size
    (bx, by), (bw, bh) = b.position, b.size
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


# ---------- Films ----------

def parse_films(text: object) -> Dict[str, str]:
    """Read `display_films`: {"DisplayPort-1": "left.mp4"}. Displays that are not
    in it show the film of the device."""
    try:
        films = json.loads(str(text or "{}"))
    except ValueError:
        return {}
    if not isinstance(films, dict):
        return {}
    return {name: film for name, film in films.items() if name and is_film_name(film)}


def parse_subtitles(text: object) -> Dict[str, str]:
    """Read `display_subtitles`: {"DisplayPort-1": "left.de.srt"}, the subtitle file
    of each display that plays a film of its own. Missing: no subtitles."""
    try:
        files = json.loads(str(text or "{}"))
    except ValueError:
        return {}
    if not isinstance(files, dict):
        return {}
    return {name: file for name, file in files.items() if name and is_subtitle_name(file)}


def main_output(outputs: List[Output], films: Dict[str, str]) -> Optional[Output]:
    """The display that shows the main film, the film of the device. It gives the
    time, the sound and the timeline. None while that display is not there: the others
    keep their own films, and the film of the device plays unseen."""
    return next((output for output in outputs if output.lit and output.name not in films), None)


def describe(outputs: List[Output], mode: str, films: Dict[str, str], loop: str, device_film: str,
             subtitles: Optional[Dict[str, str]] = None) -> Dict[str, object]:
    """What the web UI needs to know about the displays that are plugged in."""
    main = main_output(outputs, films)
    separate = display_mode(mode) == SEPARATE
    return {
        "mode": display_mode(mode),
        "loop": display_loop(loop),
        "films": films,  # also of displays that are not plugged in now
        "subtitles": subtitles or {},  # subtitle file of displays with a film of their own
        "list": [
            {
                "output": output.name,
                "model": output.model,
                "width": (output.mode or output.size)[0],
                "height": (output.mode or output.size)[1],
                "film": films.get(output.name, device_film) if separate else device_film,
                "main": output is main or not separate,
            }
            for output in outputs if output.lit and output.connected
        ],
    }


class DisplayReport:
    """The displays of this device, for its announcements. Those are frequent
    and displays change rarely, so X is asked only every few seconds."""

    MAX_AGE_SECONDS = 5.0

    def __init__(self) -> None:
        self._outputs: List[Output] = []
        self._read_at = float("-inf")

    def read(self, config, device_film: str) -> Optional[Dict[str, object]]:
        """None where the displays are not ours to arrange."""
        if not owns_the_display():
            return None
        if time.monotonic() - self._read_at > self.MAX_AGE_SECONDS:
            try:
                self._outputs = read_outputs(with_names=True)
            except (OSError, subprocess.SubprocessError):
                self._outputs = []
            self._read_at = time.monotonic()
        return describe(self._outputs, config.display_mode, config.display_films, config.display_loop, device_film,
                        config.display_subtitles)
