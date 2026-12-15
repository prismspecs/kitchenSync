#!/usr/bin/env python3
"""
A different film on each display of one computer.

To the rest of kSync this is one player with one film, the main film: it gives the
position, the sound, the sync and the timeline. Beside it runs one silent player
per other display, all on the same clock.

When films differ in length, `loop` decides (see ui/displays.py). Together: the main
film sets the length of the show. A longer film is cut there and loops with it. A
shorter one goes black at its end, is rewound in the dark and starts with the main
film again. Alone: each repeats on its own.

Used only with display_mode = separate. Everybody else gets plain GstDriver.
"""

import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional

from core.logger import log_info, log_warning
from ui.display_window import DisplayWindow
from ui.displays import TOGETHER, Output, main_output, overlap, read_outputs
from video.driver import PlayerState
from video.drivers.gst_driver import Gst, GstDriver

CHECK_SECONDS = 2.0
SAME_LENGTH_SECONDS = 0.1
# Closer than this, a correction would be seen more than the difference.
TOGETHER_SECONDS = 0.1
# How long it takes to bring a film to another moment.
CORRECTION_SECONDS = 0.5
SOON_SECONDS = 0.1
NOWHERE = (0, 0, 1920, 1080)


class SidePlayer(GstDriver):
    """The film of one display beside the main one."""

    def __init__(self, place, name: str, **options):
        super().__init__(enable_audio=False, **options)
        # Black while the film waits for its turn. Without it, the idle screen
        # would show through.
        self.backdrop = DisplayWindow(place, f"{name} background")
        self.window = DisplayWindow(place, name)
        self.shown = False
        # The moment on the clock for which the film has been rewound.
        self.due: Optional[int] = None

    def show(self, film: bool) -> None:
        """Take over the display, with the film or with black."""
        if film == self.shown:
            return
        if film:
            self.window.show()
        else:
            self.window.hide()
        self.shown = film

    def move_window(self, place) -> None:
        super().move_window(place)
        self.backdrop.move(place)

    def cleanup(self) -> None:
        super().cleanup()
        self.window.close()
        self.backdrop.close()


class DisplaysDriver(GstDriver):
    def __init__(self, films: Dict[str, str], find_film: Callable[[str], Optional[str]], loop: str = TOGETHER, **options):
        super().__init__(**options)
        self._films = films
        self._find_film = find_film
        self._together = loop == TOGETHER
        self._others: Dict[str, SidePlayer] = {}
        self._lock = threading.RLock()
        self._active = False
        self._watcher: Optional[threading.Thread] = None
        self._wake = threading.Event()
        # Subtitles: on or off for all displays, the file of the film of the
        # device, and the file of each display with a film of its own.
        self._subtitles_on = False
        self._main_subtitle: Optional[str] = None
        self._display_subtitles: Dict[str, str] = {}

    # ---------- Subtitles ----------

    def apply_subtitle_config(self, config) -> None:
        with self._lock:
            self._subtitles_on = config.subtitles_on
            self._main_subtitle = config.subtitle_file
            self._display_subtitles = dict(config.display_subtitles)
            self.set_subtitles(self.find_subtitle(self._main_subtitle), self._subtitles_on)
            for name, driver in self._others.items():
                self._set_side_subtitles(name, driver)

    def _set_side_subtitles(self, name: str, driver: "SidePlayer") -> None:
        # A display with a film of its own has the file for that film; the others
        # show the film of the device and its subtitles.
        file = self._display_subtitles.get(name) if name in self._films else self._main_subtitle
        driver.set_subtitles(driver.find_subtitle(file), self._subtitles_on)

    # ---------- One player, as seen from outside ----------

    def load(self, video_path: str) -> bool:
        with self._lock:
            self._close_others()
            if not self.window:
                try:
                    self.window = DisplayWindow(NOWHERE)
                except OSError as exc:
                    log_warning(f"No windows of our own, so only one film: {exc}", component="video")
            main = main_output(self._read_outputs(), self._films)
            if main:
                self.move_window(_place(main))
            if not super().load(video_path):
                return False
            # A sound card's clock stops with the sound; this one never does.
            self.pipeline.use_clock(Gst.SystemClock.obtain())
            return True

    def play(self) -> bool:
        with self._lock:
            self._arrange()
            started = super().play()
            # If that had to start over, it closed the others.
            self._active = True
            self._arrange()
            others = list(self._others.values())
        for driver in others:
            self._start_in_background(driver)
        self._watch()
        return started

    def pause(self) -> bool:
        with self._lock:
            for driver in self._others.values():
                driver.pause()
            return super().pause()

    def stop(self) -> None:
        with self._lock:
            self._active = False
            self._close_others()
            super().stop()
            if self.window:
                self.window.hide()

    def seek(self, seconds: float, accurate: bool = True) -> bool:
        done = super().seek(seconds, accurate)
        self._wake.set()
        return done

    def cleanup(self) -> None:
        with self._lock:
            super().cleanup()
            if self.window:
                self.window.close()
                self.window = None

    # ---------- The displays ----------

    def _read_outputs(self) -> List[Output]:
        try:
            return read_outputs()
        except (OSError, subprocess.SubprocessError) as exc:
            log_warning(f"Could not read the displays: {exc}", component="video")
            return []

    def _arrange(self) -> List[SidePlayer]:
        """Give every lit display its window and its film. Returns the players
        that are new and still have to be started."""
        if not self.window:
            return []
        outputs = [output for output in self._read_outputs() if output.lit]
        main = main_output(outputs, self._films)
        if main:
            self.move_window(_place(main))
            self.window.show()
        else:
            self.window.hide()

        # Displays can lie on top of each other until the screen keeper has
        # pulled them apart. The next check finds them in their own places.
        free = [main] if main else []
        wanted = {}
        for output in outputs:
            if output is not main and not any(overlap(output, other) for other in free):
                free.append(output)
                wanted[output.name] = _place(output)

        for name in [name for name in self._others if name not in wanted]:
            self._close(name)
        fresh = []
        for name, place in wanted.items():
            if name in self._others:
                self._others[name].move_window(place)
            else:
                driver = self._open(name, place)
                if driver:
                    fresh.append(driver)
        return fresh

    def _open(self, name: str, place) -> Optional[SidePlayer]:
        film = self._films.get(name)
        path = self._find_film(film) if film else self.video_path
        if not path:
            log_warning(f"{film} is missing. {name} shows the film of this device.", component="video")
            path = self.video_path
        driver = SidePlayer(
            place, name, debug_mode=self.debug_mode, poll_interval=self.poll_interval, crop_mode=self.crop_mode,
        )
        driver.subtitle_finder = self.subtitle_finder
        self._set_side_subtitles(name, driver)
        if not path or not driver.load(path):
            driver.cleanup()
            return None
        log_info(f"{name} at {place} shows {path}", component="video")
        self._others[name] = driver
        return driver

    def _close(self, name: str) -> None:
        self._others.pop(name).cleanup()

    def _close_others(self) -> None:
        for name in list(self._others):
            self._close(name)

    # ---------- Timing ----------

    def display_positions(self) -> Dict[str, float]:
        # Without the lock: opening a film holds it for a second, and the position
        # of the main film, read just before this, would be old by then.
        others = list(self._others.items())
        found = {name: driver.get_position_raw() for name, driver in others if driver.shown}
        return {name: round(at / Gst.SECOND, 3) for name, at in found.items() if at is not None}

    def _start_in_background(self, driver: SidePlayer) -> None:
        # Opening a film takes up to a second, and nobody should wait for it.
        threading.Thread(target=self._start, args=(driver,), daemon=True).start()

    def _start(self, driver: SidePlayer) -> None:
        origin = self._origin()
        with self._lock:
            if not self._active or driver not in self._others.values():
                return
            if origin is not None:
                driver.follow_clock(self.pipeline.get_clock(), origin)
            if self._together:
                driver.cut_at = int(self.get_duration() * Gst.SECOND) or None
            driver.backdrop.show()
            if not driver.play():
                log_warning(f"{driver.video_path} does not play", component="video")
                driver.backdrop.hide()
                return
            if not self._takes_turns(driver):
                driver.show(True)
            self._direct()

    def _origin(self) -> Optional[int]:
        """The moment on the clock at which the main film was at 0."""
        pipeline = self.pipeline
        if not pipeline:
            return None
        pipeline.get_state(2 * Gst.SECOND)  # a seek may still be under way
        position = self.get_position_raw()
        clock = pipeline.get_clock()
        return clock.get_time() - position if clock and position is not None else None

    def _takes_turns(self, driver: SidePlayer) -> bool:
        """True for a film that ends before the main one and has to wait for it."""
        return self._together and driver.get_duration() < self.get_duration() - SAME_LENGTH_SECONDS

    def _direct(self) -> float:
        """Bring the others to where the main film says they should be. Returns
        in how many seconds one of them ends or starts."""
        length, position = self.get_duration(), self.get_position_raw()
        if not length or position is None or self.state != PlayerState.PLAYING or self.is_seeking:
            return SOON_SECONDS
        now = position / Gst.SECOND % length
        wait = CHECK_SECONDS
        for name, driver in self._others.items():
            if driver.state != PlayerState.PLAYING:
                continue
            if driver.is_seeking:
                wait = min(wait, SOON_SECONDS)
                continue
            if self._takes_turns(driver):
                wait = min(wait, self._direct_turn(name, driver, now, length))
            elif self._together or abs(driver.get_duration() - length) <= SAME_LENGTH_SECONDS:
                if not self._is_in_step(name, driver, now, length):
                    self._bring_in_step(driver, now)
        return max(wait, 0.005)

    def _direct_turn(self, name: str, driver: SidePlayer, now: float, length: float) -> float:
        driver.repeats = False
        own = driver.get_duration()
        clock = self.pipeline.get_clock().get_time()
        # Rewound for a start that has not come, yet the main film is already
        # past it: somebody moved the main film.
        too_early = driver.due is not None and clock < driver.due - TOGETHER_SECONDS * Gst.SECOND
        if now < own:
            if not too_early and self._is_in_step(name, driver, now, length):
                driver.due = None
                driver.show(True)
                return own - now
            if now + CORRECTION_SECONDS < own:
                driver.due = None
                self._bring_in_step(driver, now)
                driver.show(True)
                return own - now
        driver.show(False)
        start = clock + int((length - now) * Gst.SECOND)
        if driver.due is None or abs(driver.due - start) > TOGETHER_SECONDS * Gst.SECOND:
            if driver.rewind(start):
                driver.due = start
        return length - now

    def _is_in_step(self, name: str, driver: SidePlayer, now: float, length: float) -> bool:
        theirs = driver.get_position_raw()
        if theirs is None:
            return True
        apart = (theirs / Gst.SECOND - now + length / 2) % length - length / 2
        if abs(apart) <= TOGETHER_SECONDS:
            return True
        log_info(f"{name} was {apart:+.2f}s off", component="video")
        return False

    def _bring_in_step(self, driver: SidePlayer, now: float) -> None:
        driver.follow_clock(self.pipeline.get_clock(), 0)
        driver.netclock_realign(now, CORRECTION_SECONDS)

    def _watch(self) -> None:
        if self._watcher and self._watcher.is_alive():
            return

        def loop() -> None:
            wait, arranged_at = 0.0, 0.0
            while self._active:
                self._wake.wait(wait)
                self._wake.clear()
                fresh = []
                try:
                    with self._lock:
                        if not self._active:
                            break
                        wait = self._direct()
                        if time.monotonic() - arranged_at >= CHECK_SECONDS:
                            fresh = self._arrange()
                            arranged_at = time.monotonic()
                    for driver in fresh:
                        self._start_in_background(driver)
                except Exception as exc:
                    log_warning(f"Displays: {exc}", component="video")
                    wait = CHECK_SECONDS

        self._watcher = threading.Thread(target=loop, daemon=True)
        self._watcher.start()


def _place(output: Output):
    return (*output.position, *output.size)
