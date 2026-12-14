#!/usr/bin/env python3
"""
A different film on each display of one computer.

To the rest of kSync this is one player with one film, the film of the device: it
gives the position, the sound, the sync and the timeline. Beside it runs one silent
player per other display, all on the same clock. Films of the same length stay
together, also across the loop; the others loop on their own.

Used only with display_mode = separate. Everybody else gets plain GstDriver.
"""

import subprocess
import threading
from typing import Callable, Dict, List, Optional

from core.logger import log_info, log_warning
from ui.display_window import DisplayWindow
from ui.displays import Output, main_output, overlap, read_outputs
from video.driver import PlayerState
from video.drivers.gst_driver import Gst, GstDriver

CHECK_SECONDS = 2.0
SAME_LENGTH_SECONDS = 0.1
# Closer than this, a correction would be seen more than the difference.
TOGETHER_SECONDS = 0.1
NOWHERE = (0, 0, 1920, 1080)


class DisplaysDriver(GstDriver):
    def __init__(self, films: Dict[str, str], find_film: Callable[[str], Optional[str]], **options):
        super().__init__(**options)
        self._films = films
        self._find_film = find_film
        self._others: Dict[str, GstDriver] = {}
        self._lock = threading.RLock()
        self._active = False
        self._watcher: Optional[threading.Thread] = None
        self._wake = threading.Event()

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

    def _arrange(self) -> List[GstDriver]:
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

    def _open(self, name: str, place) -> Optional[GstDriver]:
        film = self._films.get(name)
        path = self._find_film(film) if film else self.video_path
        if not path:
            log_warning(f"{film} is missing. {name} shows the film of this device.", component="video")
            path = self.video_path
        driver = GstDriver(
            debug_mode=self.debug_mode,
            enable_audio=False,
            poll_interval=self.poll_interval,
            crop_mode=self.crop_mode,
        )
        driver.window = DisplayWindow(place, name)
        if not path or not driver.load(path):
            driver.window.close()
            return None
        log_info(f"{name} at {place} shows {path}", component="video")
        self._others[name] = driver
        return driver

    def _close(self, name: str) -> None:
        driver = self._others.pop(name)
        window = driver.window
        driver.cleanup()
        window.close()

    def _close_others(self) -> None:
        for name in list(self._others):
            self._close(name)

    # ---------- Together ----------

    def _start_in_background(self, driver: GstDriver) -> None:
        # Opening a film takes up to a second, and nobody should wait for it.
        threading.Thread(target=self._start, args=(driver,), daemon=True).start()

    def _start(self, driver: GstDriver) -> None:
        origin = self._origin()
        with self._lock:
            if not self._active or driver not in self._others.values():
                return
            if origin is not None:
                driver.follow_clock(self.pipeline.get_clock(), origin)
            driver.window.show()
            if not driver.play():
                log_warning(f"{driver.video_path} does not play", component="video")
                driver.window.hide()

    def _origin(self) -> Optional[int]:
        """The moment on the clock at which the film of the device was at 0."""
        pipeline = self.pipeline
        if not pipeline:
            return None
        pipeline.get_state(2 * Gst.SECOND)  # a seek may still be under way
        position = self.get_position_raw()
        clock = pipeline.get_clock()
        return clock.get_time() - position if clock and position is not None else None

    def _keep_together(self) -> None:
        duration, position = self.get_duration(), self.get_position_raw()
        if not duration or position is None or self.state != PlayerState.PLAYING or self.is_seeking:
            return
        for name, driver in self._others.items():
            theirs = driver.get_position_raw()
            if theirs is None or driver.state != PlayerState.PLAYING:
                continue
            if abs(driver.get_duration() - duration) > SAME_LENGTH_SECONDS:
                continue
            apart = (theirs - self.get_position_raw()) / Gst.SECOND
            apart = (apart + duration / 2) % duration - duration / 2
            if abs(apart) > TOGETHER_SECONDS:
                log_info(f"{name} was {apart:+.2f}s off", component="video")
                driver.follow_clock(self.pipeline.get_clock(), 0)
                driver.netclock_realign(self.get_position_raw() / Gst.SECOND)

    def _watch(self) -> None:
        if self._watcher and self._watcher.is_alive():
            return

        def loop() -> None:
            while self._active:
                self._wake.wait(CHECK_SECONDS)
                self._wake.clear()
                try:
                    with self._lock:
                        if not self._active:
                            break
                        fresh = self._arrange()
                        self._keep_together()
                    for driver in fresh:
                        self._start_in_background(driver)
                except Exception as exc:
                    log_warning(f"Displays: {exc}", component="video")

        self._watcher = threading.Thread(target=loop, daemon=True)
        self._watcher.start()


def _place(output: Output):
    return (*output.position, *output.size)
