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
            patch.multiple(GstDriver, load=fake_load, play=fake_play, stop=fake_stop),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def fake_init(driver, **options):
        driver.options = options
        driver.window = driver.pipeline = driver.video_path = driver.loop = driver._crop = None
        driver.video_width = driver.video_height = 0
        driver.debug_mode, driver.poll_interval, driver.crop_mode = False, 0.05, "letterbox"
        driver.state = PlayerState.STOPPED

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
                display_mode=mode, display_films={}, video_file="x.mp4", usb_mount_point="",
                video_width=0, video_height=0, crop_mode="letterbox",
            )
            with self.subTest(mode=mode, where=where), \
                    patch.dict("os.environ", where, clear=True), \
                    patch.object(GstDriver, "__init__", TestDisplaysDriver.fake_init):
                self.assertEqual(type(get_video_driver("gst", config=config)).__name__, expected)


if __name__ == "__main__":
    unittest.main()
