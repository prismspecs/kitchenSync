#!/usr/bin/env python3
"""A TV switched on after boot must light up; a desktop must be left alone."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from ui import displays, screen_keeper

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
    def test_turns_on_only_connected_outputs_without_a_mode(self):
        changes = displays.arrange(displays.parse_outputs(TV_SWITCHED_ON_LATE), "mirror")
        self.assertEqual(changes, [["--output", "HDMI-A-0", "--mode", "1920x1080", "--pos", "0x0", "--scale", "1x1"]])
        self.assertEqual(displays.arrange(displays.parse_outputs(TV_ON), "mirror"), [])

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


class TestArranging(unittest.TestCase):
    """Two displays, mirrored, that should be apart."""

    BEFORE = """\
HDMI-A-0 connected 1920x1080+0+0 (normal) 1600mm x 900mm
   1920x1080     60.00*+
DP-1 connected 1920x1080+0+0 (normal) 160mm x 90mm
   1920x1080     60.00*+
DP-2 connected (normal)
   1280x720     60.00 +
"""

    def run_with(self, fails):
        calls = []

        def xrandr(command, **_):
            calls.append(command[1:])
            failed = fails(command)
            return screen_keeper.subprocess.CompletedProcess(command, int(failed), self.BEFORE, "refused" if failed else "")

        with patch.object(screen_keeper.subprocess, "run", side_effect=xrandr), \
                patch.object(screen_keeper, "log_warning") as log:
            screen_keeper.arrange_displays("separate", probe=False)
        return [call for call in calls if "--output" in call], [str(call) for call in log.call_args_list]

    def test_changes_everything_in_one_go(self):
        calls, _ = self.run_with(lambda command: False)
        self.assertEqual([call.count("--output") for call in calls], [2])

    def test_one_stubborn_display_does_not_hold_back_the_others(self):
        calls, log = self.run_with(lambda command: "DP-2" in command)
        self.assertEqual([call.count("--output") for call in calls], [2, 1, 1])
        self.assertTrue(any("Could not arrange DP-2: refused" in line for line in log))

    def test_only_something_new_is_worth_probing(self):
        off, on = {"a": ("disconnected", "disabled")}, {"a": ("connected", "enabled")}
        self.assertTrue(screen_keeper.has_new_display(off, on))
        self.assertTrue(screen_keeper.has_new_display({}, on))
        self.assertFalse(screen_keeper.has_new_display(on, off))
        self.assertFalse(screen_keeper.has_new_display(on, on))

    def test_follows_the_setting(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "ksync.ini"
            self.assertEqual(screen_keeper.wanted_mode(settings), "mirror")
            settings.write_text("[KITCHENSYNC]\nwifi_password = a%b\ndisplay_mode = separate\n")
            self.assertEqual(screen_keeper.wanted_mode(settings), "separate")
            settings.write_text("half a file")
            self.assertEqual(screen_keeper.wanted_mode(settings), "mirror")


class TestIdlePicture(unittest.TestCase):
    def test_goes_on_every_display_once(self):
        outputs = displays.parse_outputs(
            "A connected 1920x1080+0+0\nB connected 3840x2160+1920+0\nC connected 1920x1080+0+0\nD connected\n"
        )
        self.assertEqual(
            screen_keeper.idle_places(outputs, 5760, 2160), [(0, 0, 1920, 1080), (1920, 0, 3840, 2160)]
        )
        self.assertEqual(screen_keeper.idle_places([], 1024, 768), [(0, 0, 1024, 768)])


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
