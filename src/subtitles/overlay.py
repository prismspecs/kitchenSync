"""Subtitles on the screen: a textoverlay in the video path of a player.

The text comes from the .srt file and the position of the film. A probe on the
video input of the overlay turns the time stamp of each frame into a time in
the film (through the segment, so seeks and loops are right) and sets the text
when the cue changes. Every node does this alone: no network traffic, and no
effect on playback, because nothing here touches rates, seeks or clocks.
"""
import threading
from typing import Optional

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from core.logger import log_warning  # noqa: E402
from subtitles.srt import Subtitles, wrap_markup  # noqa: E402

# Must show German umlauts and Simplified Chinese.
FONT_FAMILIES = "Noto Sans CJK SC, Noto Sans, Sans Bold"
TEXT_HEIGHT = 0.045   # of the height of the frame
EDGE_PADDING = 0.05   # of the height of the frame, below the text; of the width, at the sides
WHITE, BLACK = 0xFFFFFFFF, 0xFF000000
# Pango measures in points at 96 dpi.
PIXELS_PER_POINT = 96 / 72


def make_text_overlay(name: str = "subtitles") -> Optional[Gst.Element]:
    overlay = Gst.ElementFactory.make("textoverlay", name)
    return style_text_overlay(overlay) if overlay is not None else None


def style_text_overlay(overlay: Gst.Element) -> Gst.Element:
    """The look of the subtitles: white, dark outline and shadow, bottom centre,
    wrapped at words and at characters (Chinese has no spaces), centred lines.
    It starts silent, and the size follows the frame."""
    overlay.set_property("auto-resize", False)
    overlay.set_property("silent", True)
    overlay.set_property("color", WHITE)
    overlay.set_property("draw-outline", True)
    overlay.set_property("outline-color", BLACK)
    overlay.set_property("draw-shadow", True)
    overlay.set_property("shaded-background", False)
    for prop, value in (
        ("halignment", "center"), ("valignment", "bottom"),
        ("line-alignment", "center"), ("wrap-mode", "word-char"),
    ):
        Gst.util_set_object_arg(overlay, prop, value)
    fit_to_frame(overlay, 1080, 1920)
    return overlay


def line_width_em(height: int, width: int) -> float:
    """How many letter sizes fit in a line, inside the side margins."""
    return width * (1 - 2 * EDGE_PADDING) / (height * TEXT_HEIGHT)


def fit_to_frame(overlay: Gst.Element, height: int, width: int) -> None:
    """Size and padding for a frame of this size."""
    points = max(1.0, height * TEXT_HEIGHT / PIXELS_PER_POINT)
    overlay.set_property("font-desc", f"{FONT_FAMILIES} {points:.1f}")
    overlay.set_property("ypad", int(height * EDGE_PADDING))


def frame_size(caps) -> tuple:
    """(ok_w, width, ok_h, height) of the first structure of caps.

    gst-python 1.26 (Raspberry Pi OS, Debian 13) hands the structure out in a
    wrapper that must be entered (with ... as s) before it can be read; 1.28
    hands out the structure itself."""
    structure = caps.get_structure(0)
    if not hasattr(structure, "get_int") and hasattr(structure, "__enter__"):
        with structure as entered:
            return (*entered.get_int("width"), *entered.get_int("height"))
    return (*structure.get_int("width"), *structure.get_int("height"))


class SubtitleOverlay:
    """The overlay element of one player, and what it shows."""

    def __init__(self, element: Optional[Gst.Element] = None):
        """element: a textoverlay already in the pipeline (it is styled here).
        Without one, a new one is made."""
        self.element = style_text_overlay(element) if element is not None else make_text_overlay()
        self._subs: Optional[Subtitles] = None
        self._on = False
        self._shown = None
        self._max_em = line_width_em(1080, 1920)
        self._segment = None
        self._warned = set()
        self._lock = threading.Lock()
        if self.element is not None:
            pad = self.element.get_static_pad("video_sink")
            pad.add_probe(Gst.PadProbeType.BUFFER | Gst.PadProbeType.EVENT_DOWNSTREAM, self._probe)

    @property
    def available(self) -> bool:
        return self.element is not None

    def set_subtitles(self, path: Optional[str], on: bool) -> None:
        """Use this file, shown or hidden. A file that cannot be read shows
        nothing, and is reported once."""
        subs = None
        if path:
            try:
                subs = Subtitles.from_file(path)
            except (OSError, UnicodeDecodeError) as exc:
                if path not in self._warned:
                    self._warned.add(path)
                    log_warning(f"Subtitles: cannot read {path}: {exc}", component="video")
        with self._lock:
            self._subs = subs
            self._on = bool(on and subs)
            self._shown = None
        if self.element is not None:
            self.element.set_property("silent", not self._on)
            if not self._on:
                self.element.set_property("text", "")

    def _probe(self, pad, info) -> Gst.PadProbeReturn:
        try:
            if info.type & Gst.PadProbeType.EVENT_DOWNSTREAM:
                event = info.get_event()
                if event.type == Gst.EventType.SEGMENT:
                    self._segment = event.parse_segment().copy()
                elif event.type == Gst.EventType.CAPS:
                    ok_w, width, ok_h, height = frame_size(event.parse_caps())
                    if ok_h and ok_w:
                        fit_to_frame(self.element, height, width)
                        self._max_em = line_width_em(height, width)
                        self._shown = None
                return Gst.PadProbeReturn.OK
            if not self._on:
                return Gst.PadProbeReturn.OK
            buffer, segment = info.get_buffer(), self._segment
            if buffer is None or segment is None or buffer.pts == Gst.CLOCK_TIME_NONE:
                return Gst.PadProbeReturn.OK
            stream_time = segment.to_stream_time(Gst.Format.TIME, buffer.pts)
            if stream_time == Gst.CLOCK_TIME_NONE or stream_time < 0:
                return Gst.PadProbeReturn.OK
            with self._lock:
                subs = self._subs
            text = subs.text_at(stream_time / Gst.SECOND) if subs else ""
            if text != self._shown:
                self._shown = text
                self.element.set_property("text", wrap_markup(text, self._max_em))
        except Exception as exc:  # never let subtitles stop the film
            if "probe" not in self._warned:
                self._warned.add("probe")
                log_warning(f"Subtitles: {exc}", component="video")
        return Gst.PadProbeReturn.OK
