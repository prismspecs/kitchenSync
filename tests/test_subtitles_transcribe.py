import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "subtitles"))
import transcribe as t  # noqa: E402


def mk(text, start, step=0.3):
    """Words of `text`, each `step` s long, back to back."""
    out, x = [], start
    for w in text.split():
        out.append({"word": " " + w, "start": x, "end": x + step})
        x += step
    return out


class TimestampTests(unittest.TestCase):
    def test_format(self):
        self.assertEqual(t.format_timestamp(0), "00:00:00,000")
        self.assertEqual(t.format_timestamp(3661.5), "01:01:01,500")
        self.assertEqual(t.format_timestamp(59.9996), "00:01:00,000")


class GroupTests(unittest.TestCase):
    def check(self, cues):
        for i, c in enumerate(cues):
            self.assertLessEqual(len(c["lines"]), 2)
            for line in c["lines"]:
                self.assertLessEqual(len(line), 42)
            self.assertGreater(c["end"], c["start"])
            if i:
                self.assertLessEqual(cues[i - 1]["end"], c["start"] + 1e-9)

    def test_long_run_splits_within_limits(self):
        cues = t.group_words(mk("the quick brown fox jumps over the lazy dog " * 6, 0))
        self.assertGreater(len(cues), 2)
        self.check(cues)
        for c in cues:
            self.assertLessEqual(c["end"] - c["start"], 6.0 + 1e-9)

    def test_prefers_sentence_break(self):
        words = mk("First we boil the water in a big pot.", 0, 0.2) + \
            mk("Then add the salt and stir it all together gently.", 2.0, 0.2)
        cues = t.group_words(words)
        self.check(cues)
        self.assertTrue(cues[0]["lines"][-1].endswith("pot."))

    def test_punctuation_pieces_join_the_word_before(self):
        words = [
            {"word": " about", "start": 0.0, "end": 0.3},
            {"word": " 80", "start": 0.3, "end": 0.6},
            {"word": "%", "start": 0.6, "end": 0.7},
            {"word": " 9", "start": 0.7, "end": 0.9},
            {"word": ".3", "start": 0.9, "end": 1.1},
            {"word": " quote", "start": 1.1, "end": 1.4},
            {"word": "-unquote", "start": 1.4, "end": 1.9},
            {"word": "Hello", "start": 1.9, "end": 2.2},
        ]
        cues = t.group_words(words)
        self.assertEqual(" ".join(" ".join(c["lines"]) for c in cues), "about 80% 9.3 quote-unquote Hello")

    def test_long_gap_breaks(self):
        self.assertEqual(len(t.group_words(mk("hello there", 0) + mk("good bye", 5))), 2)

    def test_minimum_duration_and_no_overlap(self):
        cues = t.group_words(mk("Yes.", 0, 0.2) + mk("No.", 0.5, 0.2))
        self.check(cues)
        self.assertGreaterEqual(cues[0]["end"] - cues[0]["start"], 0.3)

    def test_two_lines_when_over_42(self):
        cues = t.group_words(mk("one two three four five six seven eight nine ten eleven", 0, 0.2))
        self.check(cues)
        self.assertEqual(len(cues[0]["lines"]), 2)

    def test_empty(self):
        self.assertEqual(t.group_words([]), [])
        self.assertEqual(t.format_srt([]), "")


class SrtTests(unittest.TestCase):
    def test_format(self):
        s = t.format_srt([{"start": 1, "end": 2.5, "lines": ["Hi", "there"]}])
        self.assertEqual(s, "1\n00:00:01,000 --> 00:00:02,500\nHi\nthere\n\n")

    def test_atomic_write(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.srt")
            t.write_atomic(p, "x\n")
            self.assertEqual(open(p).read(), "x\n")
            self.assertEqual(os.listdir(d), ["a.srt"])


if __name__ == "__main__":
    unittest.main()
