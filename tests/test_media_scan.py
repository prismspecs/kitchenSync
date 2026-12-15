"""The list of videos notices files that arrive after startup."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from video.file_manager import VideoFileManager


def wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestMediaRescan(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.cache = tempfile.TemporaryDirectory()
        # No scan of the real media folders while building it.
        with mock.patch.object(VideoFileManager, "trigger_background_scan"):
            self.manager = VideoFileManager(cache_dir=self.cache.name, scan_usb_drives=False)
        self.manager.fallback_sources = [self.folder.name]
        self.manager.get_metadata = lambda path: {}
        self.manager._scan_interval = 0.0

    def tearDown(self):
        wait_for(lambda: not self.manager._is_scanning)
        self.folder.cleanup()
        self.cache.cleanup()

    def add(self, name, data=b"x"):
        with open(os.path.join(self.folder.name, name), "wb") as handle:
            handle.write(data)

    def names(self):
        return [item["name"] for item in self.manager.list_videos()]

    def test_a_video_copied_in_later_appears(self):
        self.add("first.mp4")
        self.assertTrue(wait_for(lambda: self.names() == ["first.mp4"]))
        self.add("second.mp4")
        self.assertTrue(wait_for(lambda: self.names() == ["first.mp4", "second.mp4"]))

    def test_a_removed_video_goes(self):
        self.add("first.mp4")
        self.add("second.mp4")
        self.assertTrue(wait_for(lambda: len(self.names()) == 2))
        os.remove(os.path.join(self.folder.name, "second.mp4"))
        self.assertTrue(wait_for(lambda: self.names() == ["first.mp4"]))

    def test_no_scan_when_nothing_changed(self):
        self.add("first.mp4")
        self.assertTrue(wait_for(lambda: self.names() == ["first.mp4"]))
        wait_for(lambda: not self.manager._is_scanning)
        with mock.patch.object(self.manager, "_perform_scan") as scan:
            for _ in range(5):
                self.manager.list_videos()
            scan.assert_not_called()

    def test_looks_at_most_every_interval(self):
        self.add("first.mp4")
        self.assertTrue(wait_for(lambda: self.names() == ["first.mp4"]))
        wait_for(lambda: not self.manager._is_scanning)
        self.manager._scan_interval = 60.0
        self.manager._last_check_time = time.time()
        self.add("second.mp4")
        time.sleep(0.1)
        self.assertEqual(self.names(), ["first.mp4"])


if __name__ == "__main__":
    unittest.main()
