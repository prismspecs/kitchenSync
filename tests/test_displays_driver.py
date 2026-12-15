"""One player per display. GStreamer and X are replaced, so this covers which film
goes where and what happens when displays come and go, not the picture itself."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

for name in ("gi", "gi.repository"):
    try:
        __import__(name)
    except ImportError:
        sys.modules[name] = MagicMock()

from ui.displays import Output  # noqa: E402
from video import get_video_driver  # noqa: E402
from video.driver import PlayerState  # noqa: E402
from video.drivers import displays_driver  # noqa: E402
from video.drivers.gst_driver import GstDriver  # noqa: E402

FHD = (1920, 1080)
SECOND = 1_000_000_000


def lit(name, x):
    return Output(name, True, size=FHD, position=(x, 0), modes=[FHD], preferred=FHD, mode=FHD)


class FakeWindow:
    def __init__(self, place, title="kSync"):
        self.place, self.visible, self.open = place, False, True

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False

    def move(self, place):
        self.place = place

    def close(self):
        self.open = self.visible = False


def fake_load(self, path):
    self.video_path, self.pipeline = path, MagicMock()
    return True


def fake_play(self):
    self.state = PlayerState.PLAYING
    return True


def fake_stop(self):
    self.state = PlayerState.STOPPED


class TestDisplaysDriver(unittest.TestCase):
    def setUp(self):
        self.outputs = [lit("A", 0), lit("B", 1920)]
        for patcher in (
            patch.object(displays_driver, "DisplayWindow", FakeWindow),
            patch.object(displays_driver, "read_outputs", lambda: self.outputs),
            patch.object(displays_driver.DisplaysDriver, "_watch", lambda self: None),
            patch.object(displays_driver.DisplaysDriver, "_origin", lambda self: 1000),
            patch.object(displays_driver.DisplaysDriver, "_start_in_background", lambda self, d: self._start(d)),
            patch.object(GstDriver, "__init__", self.fake_init),
            patch.object(displays_driver, "Gst", SimpleNamespace(SECOND=SECOND, SystemClock=MagicMock())),
            patch.multiple(GstDriver, load=fake_load, play=fake_play, stop=fake_stop, get_duration=lambda self: 10.0,
                           get_position_raw=lambda self: 0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def fake_init(driver, **options):
        driver.options = options
        driver.window = driver.pipeline = driver.video_path = driver.loop = driver._crop = None
        driver.video_width = driver.video_height = 0
        driver.debug_mode, driver.poll_interval, driver.crop_mode = False, 0.05, "letterbox"
        driver.state, driver.is_seeking = PlayerState.STOPPED, False
        driver.cut_at, driver.repeats, driver._net_clock = None, True, None
        driver.subtitle_finder, driver._subtitles = None, None
        driver._subtitle_request, driver._missing_subtitles = (None, False), set()

    def player(self, films):
        driver = displays_driver.DisplaysDriver(films, lambda name: None if "gone" in name else f"/films/{name}")
        driver.load("/films/main.mp4")
        return driver

    def seen(self, driver):
        """{x: film} for every window a visitor can see."""
        players = [driver, *driver._others.values()]
        return {p.window.place[0]: Path(p.video_path).name for p in players if p.window.visible}

    def test_each_display_shows_its_film(self):
        driver = self.player({"B": "other.mp4"})
        self.assertEqual(self.seen(driver), {}, "the idle screen stays visible until Play")
        driver.play()
        self.assertEqual(self.seen(driver), {0: "main.mp4", 1920: "other.mp4"})
        self.assertFalse(driver._others["B"].options["enable_audio"])
        driver.stop()
        self.assertEqual(self.seen(driver), {})
        driver.play()
        self.assertEqual(self.seen(driver), {0: "main.mp4", 1920: "other.mp4"})

    def test_each_display_gets_the_subtitles_of_its_film(self):
        driver = self.player({"B": "other.mp4"})
        driver.subtitle_finder = lambda name: f"/subs/{name}"
        driver.play()
        config = SimpleNamespace(subtitles_on=True, subtitle_file="main.srt", display_subtitles={"B": "other.de.srt"})
        driver.apply_subtitle_config(config)
        self.assertEqual(driver._subtitle_request, ("/subs/main.srt", True))
        self.assertEqual(driver._others["B"]._subtitle_request, ("/subs/other.de.srt", True))
        config.subtitles_on = False
        driver.apply_subtitle_config(config)
        self.assertEqual(driver._others["B"]._subtitle_request, ("/subs/other.de.srt", False))

    def test_the_others_run_on_the_clock_of_the_main_film(self):
        driver = self.player({"B": "other.mp4"})
        driver.play()
        other = driver._others["B"]
        self.assertIs(other._net_clock, driver.pipeline.get_clock())
        self.assertEqual(other._net_base_time, 1000)

    def test_the_film_of_the_device_can_be_on_the_second_display(self):
        driver = self.player({"A": "other.mp4"})
        driver.play()
        self.assertEqual(self.seen(driver), {0: "other.mp4", 1920: "main.mp4"})

    def test_a_missing_film_is_replaced_by_the_film_of_the_device(self):
        driver = self.player({"B": "gone.mp4"})
        driver.play()
        self.assertEqual(self.seen(driver), {0: "main.mp4", 1920: "main.mp4"})

    def test_displays_come_and_go_while_it_plays(self):
        self.outputs = [Output("A", False), lit("B", 0)]  # the TV was off at the start
        driver = self.player({"B": "other.mp4"})
        driver.play()
        self.assertEqual(self.seen(driver), {0: "other.mp4"}, "B keeps its own film")

        self.outputs = [lit("A", 0), lit("B", 0)]  # on, not pulled apart yet
        driver._arrange()
        self.assertEqual(self.seen(driver), {0: "main.mp4"})

        self.outputs = [lit("A", 1920), lit("B", 0)]
        for fresh in driver._arrange():
            driver._start(fresh)
        self.assertEqual(self.seen(driver), {0: "other.mp4", 1920: "main.mp4"})

        window = driver._others["B"].window
        self.outputs = [lit("A", 1920)]
        driver._arrange()
        self.assertEqual(self.seen(driver), {1920: "main.mp4"})
        self.assertFalse(window.open)

    def test_a_player_that_is_too_late_does_not_show_itself(self):
        driver = self.player({"B": "other.mp4"})
        driver.play()
        other = driver._others["B"]
        driver.stop()
        driver._start(other)
        self.assertEqual(self.seen(driver), {})


class TestDifferentLengths(unittest.TestCase):
    """A show of 10 s on display A, another film on display B. Time is simulated:
    the player is asked again whenever it wants to be."""

    LENGTHS = {"main.mp4": 10.0, "short.mp4": 6.0, "long.mp4": 14.0, "same.mp4": 10.04}

    def setUp(self):
        self.now = 100 * SECOND
        self.corrections = 0
        clock = SimpleNamespace(get_time=lambda: self.now)
        test = self

        def load(driver, path):
            driver.video_path, driver.start = path, 0
            driver.pipeline = MagicMock(get_clock=lambda: clock)
            return True

        def length(driver):
            return test.LENGTHS[Path(driver.video_path).name]

        def play(driver):
            driver.state, driver.start = PlayerState.PLAYING, driver._net_base_time or test.now
            return True

        def position(driver):
            loop = min(int(length(driver) * SECOND), driver.cut_at or 1 << 62)
            played = max(0, test.now - driver.start)
            return played % loop if driver.repeats else min(played, loop)

        def rewind(driver, start):
            driver.start = start
            return True

        def realign(driver, at, margin):
            test.corrections += 1
            driver.start = test.now - int(at * SECOND)

        def fake_init(driver, **options):
            TestDisplaysDriver.fake_init(driver, **options)
            driver._net_base_time = None

        for patcher in (
            patch.object(displays_driver, "DisplayWindow", FakeWindow),
            patch.object(displays_driver, "read_outputs", lambda: [lit("A", 0), lit("B", 1920)]),
            patch.object(displays_driver, "Gst", SimpleNamespace(SECOND=SECOND, SystemClock=MagicMock())),
            patch.object(displays_driver.DisplaysDriver, "_watch", lambda self: None),
            patch.object(displays_driver.DisplaysDriver, "_start_in_background", lambda self, d: self._start(d)),
            patch.object(GstDriver, "__init__", fake_init),
            patch.multiple(GstDriver, load=load, play=play, stop=fake_stop, get_duration=length,
                           get_position_raw=position, rewind=rewind, netclock_realign=realign),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def playing(self, film, loop="together"):
        driver = displays_driver.DisplaysDriver({"B": film}, lambda name: f"/films/{name}", loop)
        driver.load("/films/main.mp4")
        driver.play()
        return driver, driver._others["B"]

    def seen(self, driver, seconds):
        """What display B shows, second by second: its position, None for black."""
        other, shown, end = driver._others["B"], [], self.now + seconds * SECOND
        sample = self.now + SECOND // 2
        while self.now < end:
            step = self.now + int(driver._direct() * SECOND)
            while sample <= step and sample < end:
                self.now = sample
                self.assertTrue(other.backdrop.visible, "the idle screen never shows through")
                shown.append(round(other.get_position_raw() / SECOND, 1) if other.window.visible else None)
                sample += SECOND
            self.now = step
        return shown

    def test_a_shorter_film_goes_black_until_the_main_film_starts_over(self):
        driver, _ = self.playing("short.mp4")
        once = [0.5, 1.5, 2.5, 3.5, 4.5, 5.5, None, None, None, None]
        self.assertEqual(self.seen(driver, 30), once * 3)
        self.assertEqual(self.corrections, 0, "every start was prepared in the dark")

    def test_a_longer_film_is_cut_where_the_main_film_ends(self):
        driver, _ = self.playing("long.mp4")
        self.assertEqual(self.seen(driver, 20), [n + 0.5 for n in range(10)] * 2)
        self.assertEqual(self.corrections, 0)

    def test_on_their_own_every_film_repeats(self):
        driver, _ = self.playing("short.mp4", loop="alone")
        self.assertEqual(self.seen(driver, 12), [0.5, 1.5, 2.5, 3.5, 4.5, 5.5] * 2)
        self.assertEqual(driver.display_positions(), {"B": 0.0})

    def test_a_few_frames_more_or_less_do_not_matter(self):
        driver, other = self.playing("same.mp4")
        self.assertNotIn(None, self.seen(driver, 60))
        self.assertEqual(self.corrections, 0)
        self.assertTrue(other.repeats)

    def test_moving_the_main_film_moves_the_shorter_one(self):
        driver, _ = self.playing("short.mp4")
        self.seen(driver, 8)  # dark and rewound
        driver.start = self.now - 2 * SECOND  # somebody goes back to 0:02
        self.assertEqual(self.seen(driver, 10), [2.5, 3.5, 4.5, 5.5, None, None, None, None, 0.5, 1.5])
        driver.start = self.now - 7 * SECOND  # and on to 0:07
        self.assertEqual(self.seen(driver, 4), [None, None, None, 0.5])

    def test_a_film_that_joins_late_waits_if_its_turn_is_over(self):
        driver, other = self.playing("short.mp4")
        self.now += 8 * SECOND
        driver._close_others()
        for fresh in driver._arrange():
            driver._start(fresh)
        self.assertFalse(driver._others["B"].window.visible)
        self.assertEqual(self.seen(driver, 4), [None, None, 0.5, 1.5])


class TestChoosingThePlayer(unittest.TestCase):
    def test_only_a_device_that_asks_for_it_gets_the_new_player(self):
        environment = {"DISPLAY": ":0"}
        desktop = {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "GNOME"}
        for mode, where, expected in (
            ("mirror", environment, "GstDriver"),
            ("separate", environment, "DisplaysDriver"),
            ("separate", desktop, "GstDriver"),
        ):
            config = SimpleNamespace(
                display_mode=mode, display_films={}, display_loop="together", video_file="x.mp4", usb_mount_point="",
                video_width=0, video_height=0, crop_mode="letterbox",
            )
            with self.subTest(mode=mode, where=where), \
                    patch.dict("os.environ", where, clear=True), \
                    patch.object(GstDriver, "__init__", TestDisplaysDriver.fake_init):
                self.assertEqual(type(get_video_driver("gst", config=config)).__name__, expected)


if __name__ == "__main__":
    unittest.main()
