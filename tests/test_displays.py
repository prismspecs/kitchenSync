"""Several displays on one computer: arranging them and giving each its film."""

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from ui import displays  # noqa: E402
from ui.displays import Output, arrange  # noqa: E402

# From the mini PC, shortened: a TV on HDMI and a monitor on USB-C, mirrored.
XRANDR = """\
Screen 0: minimum 320 x 200, current 1920 x 1080, maximum 16384 x 16384
DisplayPort-0 disconnected primary (normal left inverted right x axis y axis)
\tsubconnector: Unknown 
HDMI-A-0 connected 1920x1080+0+0 (normal left inverted right x axis y axis) 1600mm x 900mm
\tEDID: 
\t\t00ffffffffffff001e55484401000000
\t\t011d0103807944780aec6ba056479c25
\t\t10484a27cf000101010181408180818f
\t\t8b000101a940023a801871382d40582c
\t\t450040846300001e023a80d072382d40
\t\t102c458040846300001e000000fd0031
\t\t4c0f513c000a202020202020000000fc
\t\t004752554e4449472054560a2020010a
\tGAMMA_LUT_SIZE: 4096 
   1920x1080     60.00*+  50.00    59.94  
   1280x1024     75.02    60.02  
   1280x720      60.00    50.00    59.94  
DisplayPort-1 connected 1920x1080+0+0 (normal left inverted right x axis y axis) 160mm x 90mm
   1920x1080     60.00*+  50.00    59.94  
   1280x720      60.00    50.00    59.94  
DisplayPort-2 disconnected (normal left inverted right x axis y axis)
"""

FHD, UHD, HD, SQUARE = (1920, 1080), (3840, 2160), (1280, 720), (1280, 1024)


def output(name, best=FHD, modes=None, at=None, shown=None, mode=None, connected=True):
    """A display. `at`: its place on the desktop, None for a dark one."""
    lit = at is not None
    return Output(
        name, connected, size=(shown or mode or best) if lit else None, position=at or (0, 0),
        modes=modes or [best, HD], preferred=best, mode=(mode or best) if lit else None,
    )


class TestReading(unittest.TestCase):
    def test_real_xrandr_text(self):
        outputs = displays.parse_outputs(XRANDR)
        self.assertEqual([o.name for o in outputs], ["DisplayPort-0", "HDMI-A-0", "DisplayPort-1", "DisplayPort-2"])
        self.assertEqual([o.connected for o in outputs], [False, True, True, False])
        tv = outputs[1]
        self.assertEqual((tv.model, tv.size, tv.position), ("GRUNDIG TV", FHD, (0, 0)))
        self.assertEqual((tv.modes, tv.preferred, tv.mode), ([FHD, SQUARE, HD], FHD, FHD))
        self.assertFalse(outputs[3].lit)

    def test_a_tv_that_left_can_still_have_a_place(self):
        tv = displays.parse_outputs("HDMI-A-0 disconnected 1920x1080+1920+0 (normal left) 0mm x 0mm\n")[0]
        self.assertEqual((tv.connected, tv.lit, tv.position), (False, True, (1920, 0)))

    def test_modes_with_names_of_their_own_count_as_fine(self):
        for mode in ("   1920x1080i    60.00*", "   custom        60.00*", ""):
            text = f"A connected 1920x1080+0+0 (normal)\n{mode}\n   1280x720      60.00 +\n"
            for wanted in ("mirror", "separate"):
                self.assertEqual(arrange(displays.parse_outputs(text), wanted), [])

    def test_a_portrait_display(self):
        text = "A connected 1080x1920+0+0 right (normal left)\n   1920x1080     60.00*+\n"
        portrait = displays.parse_outputs(text)
        self.assertEqual((portrait[0].size, portrait[0].mode), ((1080, 1920), (1080, 1920)))
        self.assertEqual(arrange(portrait, "mirror"), [])
        changes = arrange(portrait + [output("B", at=(0, 0))], "separate")
        self.assertEqual(changes, [change("B", "1920x1080", "1080x0")])
        portrait[0].position = (500, 0)
        self.assertEqual(arrange(portrait, "mirror"), [change("A", "1920x1080")])

    def test_unnamed_monitors(self):
        for edid in (b"", b"\0" * 128, b"\xff" * 60):
            self.assertEqual(displays.monitor_name(edid), "")


def change(name, mode, pos="0x0", *scale):
    return ["--output", name, "--mode", mode, "--pos", pos, *(scale or ("--scale", "1x1"))]


class TestMirror(unittest.TestCase):
    def test_nothing_changes_when_it_is_right_already(self):
        self.assertEqual(arrange(displays.parse_outputs(XRANDR), "mirror"), [])

    def test_a_display_that_is_alone_is_left_as_it_is(self):
        # Somebody may have set 1080p on a 4K TV on purpose, as on a Pi 4.
        for mode in ("mirror", "separate"):
            alone = output("A", UHD, [UHD, FHD], at=(0, 0), mode=FHD)
            self.assertEqual(arrange([alone, output("B", connected=False)], mode), [])

    def test_side_by_side_becomes_the_same_picture(self):
        changes = arrange([output("A", at=(0, 0)), output("B", at=(1920, 0))], "mirror")
        self.assertEqual(changes, [change("B", "1920x1080")])

    def test_the_last_display_left_moves_to_where_the_picture_is(self):
        changes = arrange([output("A", at=(0, 0), connected=False), output("B", at=(1920, 0))], "mirror")
        self.assertEqual(changes, [change("B", "1920x1080")])

    def test_a_4k_tv_and_a_smaller_monitor_meet_at_what_both_can_show(self):
        tv = output("TV", UHD, [UHD, FHD, HD], at=(0, 0))
        self.assertEqual(
            arrange([tv, output("M")], "mirror"), [change("TV", "1920x1080"), change("M", "1920x1080")]
        )

    def test_displays_with_nothing_in_common_get_a_scaled_picture(self):
        tv, old = output("TV", FHD, [FHD], at=(0, 0)), output("OLD", (1440, 900), [(1440, 900)])
        self.assertEqual(
            arrange([tv, old], "mirror"), [change("OLD", "1440x900", "0x0", "--scale-from", "1920x1080")]
        )
        settled = output("OLD", (1440, 900), [(1440, 900)], at=(0, 0), shown=FHD, mode=(1440, 900))
        self.assertEqual(arrange([tv, settled], "mirror"), [])
        self.assertEqual(arrange([settled], "mirror"), [change("OLD", "1440x900")])

    def test_a_display_that_was_dark_is_switched_on(self):
        for mode in ("mirror", "separate"):
            self.assertEqual(arrange([output("TV")], mode), [change("TV", "1920x1080")])

    def test_no_display_is_no_problem(self):
        for mode in ("mirror", "separate"):
            self.assertEqual(arrange([output("TV", connected=False)], mode), [])
            self.assertEqual(arrange([], mode), [])


class TestSeparate(unittest.TestCase):
    def test_mirrored_displays_are_pulled_apart(self):
        changes = arrange(displays.parse_outputs(XRANDR), "separate")
        self.assertEqual(changes, [change("DisplayPort-1", "1920x1080", "1920x0")])

    def test_side_by_side_stays(self):
        self.assertEqual(arrange([output("A", at=(0, 0)), output("B", at=(1920, 0))], "separate"), [])

    def test_a_new_display_does_not_move_the_one_that_is_playing(self):
        # "A" comes first in the list but was plugged in last.
        changes = arrange([output("A"), output("B", at=(0, 0))], "separate")
        self.assertEqual(changes, [change("A", "1920x1080", "1920x0")])

    def test_several_new_displays_line_up(self):
        changes = arrange([output("A", at=(0, 0)), output("B"), output("C", UHD)], "separate")
        self.assertEqual(changes, [change("B", "1920x1080", "1920x0"), change("C", "3840x2160", "3840x0")])

    def test_a_tv_that_is_off_keeps_its_place(self):
        outputs = [output("A", at=(0, 0), connected=False), output("B", at=(1920, 0)), output("C")]
        self.assertEqual(arrange(outputs, "separate"), [change("C", "1920x1080", "3840x0")])

    def test_every_display_gets_its_own_resolution_back(self):
        tv = output("TV", UHD, [UHD, FHD], at=(0, 0), mode=FHD)
        changes = arrange([tv, output("M", at=(0, 0))], "separate")
        self.assertEqual(changes, [change("TV", "3840x2160", "1920x0")])


class TestFilms(unittest.TestCase):
    OUTPUTS = [output("A", at=(0, 0)), output("B", at=(1920, 0))]

    def films(self, mode, films, outputs=OUTPUTS):
        report = displays.describe(outputs, mode, films, "together", "x.mp4")
        return [(d["output"], d["film"], d["main"]) for d in report["list"]]

    def test_mirrored_displays_show_the_film_of_the_device(self):
        self.assertEqual(self.films("mirror", {"B": "y.mp4"}), [("A", "x.mp4", True), ("B", "x.mp4", True)])

    def test_each_display_shows_its_own(self):
        self.assertEqual(self.films("separate", {"B": "y.mp4"}), [("A", "x.mp4", True), ("B", "y.mp4", False)])
        self.assertEqual(self.films("separate", {"A": "y.mp4"}), [("A", "y.mp4", False), ("B", "x.mp4", True)])
        self.assertEqual(self.films("separate", {}), [("A", "x.mp4", True), ("B", "x.mp4", False)])

    def test_no_display_takes_over_the_film_of_a_missing_one(self):
        # The TV was off when the computer started.
        outputs = [output("A", connected=False), output("B", at=(0, 0))]
        self.assertEqual(self.films("separate", {"B": "y.mp4"}, outputs), [("B", "y.mp4", False)])
        self.assertIsNone(displays.main_output(outputs, {"B": "y.mp4"}))

    def test_only_film_names_are_accepted(self):
        good = displays.parse_films('{"A": "50% off.mp4", "B": "../ksync.ini", "C": "leader.py", "": "x.mp4", "D": 3}')
        self.assertEqual(good, {"A": "50% off.mp4"})
        for bad in ("", None, "nonsense", "[]", '"x"'):
            self.assertEqual(displays.parse_films(bad), {})


if __name__ == "__main__":
    unittest.main()
