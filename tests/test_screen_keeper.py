#!/usr/bin/env python3
"""A TV switched on after boot must light up; a desktop must be left alone."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from ui import screen_keeper

# What a mini PC printed on 2026-12-14 after its TV was switched on 30 minutes
# into a show: connected, but no mode set, so the TV stayed dark.
TV_SWITCHED_ON_LATE = """\
Screen 0: minimum 320 x 200, current 1024 x 768, maximum 16384 x 16384
DisplayPort-0 disconnected primary (normal left inverted right x axis y axis)
HDMI-A-0 connected (normal left inverted right x axis y axis)
   1920x1080     60.00 +  50.00    59.94
DisplayPort-1 disconnected (normal left inverted right x axis y axis)
"""
TV_ON = TV_SWITCHED_ON_LATE.replace(
    "HDMI-A-0 connected (", "HDMI-A-0 connected primary 1920x1080+0+0 ("
)


class TestDarkDisplays(unittest.TestCase):
    def test_finds_only_connected_outputs_without_a_mode(self):
        self.assertEqual(screen_keeper.dark_outputs(TV_SWITCHED_ON_LATE), ["HDMI-A-0"])
        self.assertEqual(screen_keeper.dark_outputs(TV_ON), [])

    def test_reads_the_kernel_status(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, status, enabled in (
                ("card0-HDMI-A-1", "connected", "disabled"),
                ("card0-DP-1", "disconnected", "disabled"),
            ):
                connector = Path(folder) / name
                connector.mkdir()
                (connector / "status").write_text(status + "\n")
                (connector / "enabled").write_text(enabled + "\n")
            (Path(folder) / "card0").mkdir()

            connectors = screen_keeper.read_connectors(Path(folder))
            self.assertEqual(len(connectors), 2)
            self.assertTrue(screen_keeper.has_dark_display(connectors))

            (Path(folder) / "card0-HDMI-A-1" / "enabled").write_text("enabled\n")
            self.assertFalse(screen_keeper.has_dark_display(screen_keeper.read_connectors(Path(folder))))


class TestOwnership(unittest.TestCase):
    def test_runs_on_nodes_and_never_on_a_desktop(self):
        for environment, expected in (
            ({"DISPLAY": ":0"}, True),
            ({}, False),
            ({"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, False),
            ({"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, False),
        ):
            with self.subTest(environment=environment), \
                    patch.dict(screen_keeper.os.environ, environment, clear=True), \
                    patch.object(screen_keeper.subprocess, "Popen") as popen:
                screen_keeper.start_screen_keeper()
                self.assertEqual(popen.called, expected)

    def test_idle_image_ships_with_the_code(self):
        self.assertTrue(screen_keeper.IDLE_IMAGE.is_file())


if __name__ == "__main__":
    unittest.main()
