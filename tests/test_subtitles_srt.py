import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from subtitles.srt import Subtitles, parse_srt, to_markup, wrap_markup  # noqa: E402
from ui.displays import parse_subtitles  # noqa: E402
from video.subtitle_control import is_subtitle_only_update  # noqa: E402
from video.file_manager import is_subtitle_name  # noqa: E402

SAMPLE = (
    "1\n00:00:01,000 --> 00:00:02,500\nHallo Welt\n\n"
    "2\n00:00:03,000 --> 00:00:04,000\n<i>Straße</i> &amp; Äpfel\nzweite Zeile\n\n"
)


class SrtTests(unittest.TestCase):
    def test_lookup(self):
        subs = Subtitles.from_text(SAMPLE)
        self.assertEqual(len(subs), 2)
        self.assertEqual(subs.text_at(0.5), "")
        self.assertEqual(subs.text_at(1.0), "Hallo Welt")
        self.assertEqual(subs.text_at(2.49), "Hallo Welt")
        self.assertEqual(subs.text_at(2.5), "")
        self.assertEqual(subs.text_at(2.9), "")
        self.assertEqual(subs.text_at(3.5), "<i>Straße</i> &amp; Äpfel\nzweite Zeile")
        self.assertEqual(subs.text_at(99), "")

    def test_bom_crlf_and_no_trailing_blank_line(self):
        text = "﻿" + SAMPLE.rstrip("\n").replace("\n", "\r\n")
        self.assertEqual(len(parse_srt(text)), 2)

    def test_extra_blank_lines_and_malformed_blocks(self):
        text = (
            "\n\n\n1\n00:00:01,000 --> 00:00:02,000\nA\n\n\n\n\n"
            "garbage\nno times here\n\n"
            "3\n00:00:xx --> 00:00:09,000\nbroken\n\n"
            "4\n00:00:05,000 --> 00:00:04,000\nbackwards\n\n"
            "5\n00:00:06,000 --> 00:00:07,000\nB"
        )
        self.assertEqual([cue.text for cue in parse_srt(text)], ["A", "B"])

    def test_missing_index_line(self):
        self.assertEqual(len(parse_srt("00:00:01,000 --> 00:00:02,000\nA\n")), 1)

    def test_markup_is_safe(self):
        self.assertEqual(to_markup("a < b & c > d"), "a &lt; b &amp; c &gt; d")
        self.assertEqual(to_markup("<font color=red>x</font>"), "x")
        self.assertEqual(to_markup("{\\an8}top"), "top")
        self.assertEqual(to_markup("<b>open"), "<b>open</b>")
        self.assertEqual(to_markup("close</i>"), "close")
        self.assertEqual(to_markup("<b><i>x</b>y"), "<b><i>x</i></b>y")

    def test_unsorted_and_overlapping_cues(self):
        text = (
            "2\n00:00:05,000 --> 00:00:06,000\nlate\n\n"
            "1\n00:00:01,000 --> 00:00:10,000\nlong\n\n"
        )
        subs = Subtitles.from_text(text)
        self.assertEqual(subs.text_at(2), "long")
        self.assertEqual(subs.text_at(5.5), "late")

    def test_from_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.srt")
            with open(path, "wb") as handle:
                handle.write(b"\xef\xbb\xbf" + SAMPLE.encode("utf-8"))
            self.assertEqual(len(Subtitles.from_file(path)), 2)
            with open(path, "wb") as handle:
                handle.write(b"\xff\xfe\x00bad")
            with self.assertRaises(UnicodeDecodeError):
                Subtitles.from_file(path)
            with self.assertRaises(OSError):
                Subtitles.from_file(os.path.join(folder, "missing.srt"))

    def test_is_subtitle_name(self):
        for good in ("a.srt", "Noodles.DE.SRT", "x y.srt"):
            self.assertTrue(is_subtitle_name(good), good)
        for bad in ("a.mp4", "../a.srt", "d/a.srt", "d\\a.srt", ".a.srt", ".srt", "a.srt\0", "", None, 5):
            self.assertFalse(is_subtitle_name(bad), bad)

    def test_wrap_chinese_without_spaces_and_not_before_punctuation(self):
        text = "这是一个很长的简体中文字幕示例，用来测试在没有空格的情况下是否能够正确地自动换行，并且保持居中显示。"
        wrapped = wrap_markup(text, 30)
        lines = wrapped.split("\n")
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), text)
        self.assertTrue(all(len(line) <= 31 for line in lines))
        self.assertFalse(any(line[0] in "，。" for line in lines))

    def test_wrap_latin_at_spaces_and_keeps_markup(self):
        wrapped = wrap_markup("<i>aaa</i> bbb ccc ddd eee fff ggg hhh iii jjj kkk lll mmm nnn ooo", 20)
        self.assertEqual(wrapped.replace("\n", " "), "<i>aaa</i> bbb ccc ddd eee fff ggg hhh iii jjj kkk lll mmm nnn ooo")
        self.assertGreater(wrapped.count("\n"), 0)
        self.assertEqual(wrap_markup("short", 20), "short")

    def test_parse_subtitles_config_value(self):
        self.assertEqual(parse_subtitles('{"DP-1": "a.de.srt", "DP-2": "../x.srt", "DP-3": "b.mp4"}'), {"DP-1": "a.de.srt"})
        self.assertEqual(parse_subtitles("nonsense"), {})
        self.assertEqual(parse_subtitles(None), {})

    def test_subtitle_only_update(self):
        self.assertTrue(is_subtitle_only_update({"subtitles_on": True}))
        self.assertTrue(is_subtitle_only_update({"subtitle_file": "a.srt", "display_subtitles": "{}"}))
        self.assertFalse(is_subtitle_only_update({"subtitles_on": True, "crop_mode": "letterbox"}))
        self.assertFalse(is_subtitle_only_update({}))


class FrameSizeTests(unittest.TestCase):
    """gst-python 1.26 wraps the caps structure (enter it to read it); 1.28 does not.
    The Pi 4 logged "'StructureWrapper' object has no attribute 'get_int'"."""

    class Structure:
        def get_int(self, name):
            return True, {"width": 1280, "height": 720}[name]

    class Wrapper:
        def __init__(self, structure):
            self.structure = structure

        def __enter__(self):
            return self.structure

        def __exit__(self, *exc):
            return False

    class Caps:
        def __init__(self, structure):
            self.structure = structure

        def get_structure(self, index):
            return self.structure

    def test_plain_structure(self):
        from subtitles.overlay import frame_size

        self.assertEqual(frame_size(self.Caps(self.Structure())), (True, 1280, True, 720))

    def test_wrapped_structure(self):
        from subtitles.overlay import frame_size

        self.assertEqual(frame_size(self.Caps(self.Wrapper(self.Structure()))), (True, 1280, True, 720))


if __name__ == "__main__":
    unittest.main()
