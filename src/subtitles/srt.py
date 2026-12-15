"""Read an .srt subtitle file and look up the text for a moment in the film.

Pure Python, no GStreamer. The text that comes out is Pango markup, ready for
textoverlay: &, < and > are escaped, and <i>, <b> and <u> are kept (balanced);
every other tag, and the {\\an8} style codes some editors write, is dropped.
"""
import bisect
import html
import re
import unicodedata
from typing import List, NamedTuple, Optional

TIME_RE = re.compile(
    r"(\d+):(\d{1,2}):(\d{1,2})(?:[,.](\d{1,3}))?\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})(?:[,.](\d{1,3}))?"
)
TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)[^>]*>")
STYLE_CODE_RE = re.compile(r"\{\\[^}]*\}")
KEPT_TAGS = {"i", "b", "u"}


class Cue(NamedTuple):
    start: float
    end: float
    text: str


def _seconds(hours: str, minutes: str, seconds: str, fraction: Optional[str]) -> float:
    millis = int((fraction or "0").ljust(3, "0"))
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + millis / 1000.0


def to_markup(text: str) -> str:
    """Escape text for Pango, keeping balanced <i>, <b> and <u>."""
    text = STYLE_CODE_RE.sub("", text)
    out: List[str] = []
    open_tags: List[str] = []
    position = 0

    def plain(chunk: str) -> None:
        # Files sometimes hold entities such as &amp;; show what they mean.
        out.append(html.escape(html.unescape(chunk), quote=False))

    for match in TAG_RE.finditer(text):
        plain(text[position:match.start()])
        position = match.end()
        closing, name = match.group(1) == "/", match.group(2).lower()
        if name not in KEPT_TAGS:
            continue
        if not closing:
            open_tags.append(name)
            out.append(f"<{name}>")
        elif name in open_tags:
            # Close what was opened after it first, so the markup stays nested.
            while open_tags:
                top = open_tags.pop()
                out.append(f"</{top}>")
                if top == name:
                    break
    plain(text[position:])
    while open_tags:
        out.append(f"</{open_tags.pop()}>")
    return "".join(out)


def parse_srt(content: str) -> List[Cue]:
    """All cues of an srt text, sorted by start. Blocks that make no sense are skipped."""
    content = content.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    cues: List[Cue] = []
    for block in re.split(r"\n\s*\n", content):
        lines = [line for line in block.split("\n")]
        while lines and not lines[0].strip():
            lines.pop(0)
        # The index line is optional, and is not trusted.
        index = next((i for i, line in enumerate(lines[:2]) if TIME_RE.search(line)), None)
        if index is None:
            continue
        match = TIME_RE.search(lines[index])
        start = _seconds(*match.group(1, 2, 3, 4))
        end = _seconds(*match.group(5, 6, 7, 8))
        if end <= start:
            continue
        text = to_markup("\n".join(line.strip() for line in lines[index + 1:]).strip())
        if text:
            cues.append(Cue(start, end, text))
    cues.sort(key=lambda cue: cue.start)
    return cues


class Subtitles:
    """The cues of one file, with a fast lookup by time."""

    def __init__(self, cues: List[Cue]):
        self.cues = sorted(cues, key=lambda cue: cue.start)
        self._starts = [cue.start for cue in self.cues]

    @classmethod
    def from_text(cls, content: str) -> "Subtitles":
        return cls(parse_srt(content))

    @classmethod
    def from_file(cls, path: str) -> "Subtitles":
        """Raises OSError or UnicodeDecodeError when the file cannot be read."""
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            return cls.from_text(handle.read())

    def __len__(self) -> int:
        return len(self.cues)

    def text_at(self, seconds: float) -> str:
        """The text shown at this moment, "" between cues. Where cues overlap,
        the one that started last wins."""
        index = bisect.bisect_right(self._starts, seconds) - 1
        # Walk back over earlier cues only while they could still be showing.
        while index >= 0:
            cue = self.cues[index]
            if seconds < cue.end:
                return cue.text
            index -= 1
            if index >= 0 and seconds - self.cues[index].start > 60:
                break
        return ""


# ---------- Line breaks ----------
# textoverlay wraps at the full width of the frame, so text touches both edges.
# These breaks keep it inside a margin instead. Widths are estimates in em
# (the size of the letters): CJK characters are one em wide, Latin ones less.

TOKEN_RE = re.compile(r"<[^>]*>|&[a-zA-Z0-9#]+;|.", re.S)
LATIN_EM = 0.6
# Never start a line with these; never end one with an opening bracket.
NO_LINE_START = set("，。、；：！？）」』》】,.;:!?)]}%")
NO_LINE_END = set("（「『《【([{")


def _em(char: str) -> float:
    if unicodedata.east_asian_width(char) in ("W", "F"):
        return 1.0
    return LATIN_EM * (0.5 if char == " " else 1.0)


def wrap_markup(text: str, max_em: float) -> str:
    """Break lines of Pango markup that are wider than max_em, at spaces when
    there is one and between any two characters otherwise (Chinese)."""
    if max_em <= 0:
        return text
    return "\n".join(_wrap_line(line, max_em) for line in text.split("\n"))


def _wrap_line(line: str, max_em: float) -> str:
    tokens = TOKEN_RE.findall(line)
    out: List[str] = []
    width = 0.0
    last_space = None  # index in out of the last space on this line, and the width after it
    for token in tokens:
        if token.startswith("<"):
            out.append(token)
            continue
        char = html.unescape(token)[:1] or token
        em = _em(char)
        if width + em > max_em and char != " " and out:
            if last_space is not None:
                index, after = last_space
                out[index] = "\n"
                width = width - after
            elif char in NO_LINE_START or (out and out[-1] and html.unescape(out[-1]) in NO_LINE_END):
                pass  # let this one hang over; the next break comes soon enough
            else:
                out.append("\n")
                width = 0.0
            last_space = None
        out.append(token)
        width += em
        if char == " ":
            last_space = (len(out) - 1, width)
    return "".join(out)
