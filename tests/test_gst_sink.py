"""The video sink kSync builds must take video at its input.

playbin only picks a decoder whose output the sink accepts. When the subtitle
overlay's text input became the GL bin's input, the bin accepted only text, no
decoder fitted, and a Pi 4 fell back to fakesink (2026-12-15).

The sinks are built with the real GStreamer, in a fresh Python: other tests put a
stand-in for gi into sys.modules. Skipped where GStreamer is not installed.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PROBE = r"""
import json, os, sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
try:
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
except (ImportError, ValueError):
    print(json.dumps({"skip": "no GStreamer"})); sys.exit()
if not all(Gst.ElementFactory.find(n) for n in ("textoverlay", "glimagesink", "videoconvert")):
    print(json.dumps({"skip": "no textoverlay or glimagesink"})); sys.exit()
from video.drivers.gst_driver import GstDriver

options = json.loads(sys.argv[2])
driver = GstDriver.__new__(GstDriver)
driver.video_sink_name = None
driver.crop_mode = options.get("crop_mode", "letterbox")
driver.video_width = options.get("width", 0)
driver.video_height = options.get("height", 0)
driver.window = None
driver._crop = None
driver._subtitles = None
driver._subtitle_request = (None, False)
if options.get("wrapper"):
    sink, name = driver._with_text_overlay(Gst.ElementFactory.make("fakesink", None)), "wrapper"
else:
    with patch.dict(os.environ, {"DISPLAY": ":99"}), patch.object(GstDriver, "_show_in_window"):
        sink, name = driver._create_video_sink()
caps = sink.get_static_pad("sink").query_caps(None)
overlay = sink.get_by_name("subtitles")
print(json.dumps({
    "name": name,
    "caps": caps.to_string()[:200],
    "takes_video": caps.is_subset(Gst.Caps.from_string("video/x-raw(ANY)")),
    "takes_decoded": caps.can_intersect(Gst.Caps.from_string("video/x-raw, format=I420, width=1920, height=1080")),
    "overlay": overlay is not None,
    "video_linked": overlay is not None and overlay.get_static_pad("video_sink").get_peer() is not None,
    "text_linked": overlay is not None and overlay.get_static_pad("text_sink").get_peer() is not None,
    "subtitles": driver._subtitles is not None,
    "crop": driver._crop is not None,
}))
"""


def probe(**options):
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(ROOT / "src"), json.dumps(options)],
        capture_output=True, text=True, timeout=60,
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    if not lines:
        raise AssertionError(f"probe printed nothing: {result.stderr[-1000:]}")
    found = json.loads(lines[-1])
    if "skip" in found:
        raise unittest.SkipTest(found["skip"])
    return found


class TestVideoSinkInput(unittest.TestCase):
    def assert_video_reaches_the_overlay(self, found):
        self.assertTrue(found["takes_video"], found["caps"])
        self.assertTrue(found["takes_decoded"], found["caps"])
        self.assertTrue(found["overlay"])
        self.assertTrue(found["video_linked"])
        self.assertFalse(found["text_linked"])
        self.assertTrue(found["subtitles"])

    def test_gl_bin(self):
        found = probe()
        self.assertEqual(found["name"], "gl-optimized-bin")
        self.assert_video_reaches_the_overlay(found)

    def test_scaled_gl_bin(self):
        found = probe(width=1280, height=720)
        self.assertEqual(found["name"], "gl-optimized-bin")
        self.assert_video_reaches_the_overlay(found)

    def test_cropped_gl_bin(self):
        found = probe(crop_mode="crop-to-fill", width=1280, height=720)
        self.assertTrue(found["crop"])
        self.assert_video_reaches_the_overlay(found)

    def test_plain_sink_wrapper(self):
        self.assert_video_reaches_the_overlay(probe(wrapper=True))


if __name__ == "__main__":
    unittest.main()
