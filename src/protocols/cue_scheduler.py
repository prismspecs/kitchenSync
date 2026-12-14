#!/usr/bin/env python3
"""Fire the cues of one protocol as the video plays."""

import bisect
import time
from typing import Any, Dict, List, Optional

from core.logger import log_info

# Playback moves in small steps. A larger one is a wrong reading, or a jump that
# nobody announced with reset(), and is believed only when it stays.
STEP_SECONDS = 1.0
DOUBT_SECONDS = 0.3
# After a hiccup of the player up to this long, cues are sent late, not skipped.
CATCH_UP_SECONDS = 5.0


class CueScheduler:
    """Sends each cue of its protocol once per loop, through send(cue).

    A cue can move a motor. So one sent twice, or at the wrong moment, is as bad
    as one not sent, and the position that the player reports is checked first.
    """

    def __init__(self, output: Any, protocol: str):
        self.output = output
        self.protocol = protocol
        self.schedule: List[Dict[str, Any]] = []
        self.is_running = False
        self.video_duration: Optional[float] = None
        self.loop_count = 0
        self._moment = 0.0  # up to here the cues are sent
        self._next_cue_index = 0
        self._doubt_since: Optional[float] = None

    def accepts(self, cue: Dict[str, Any]) -> bool:
        return cue.get("protocol") == self.protocol

    def send(self, cue: Dict[str, Any]) -> None:
        self.output.send_cue(cue)

    def _log(self, text: str) -> None:
        log_info(f"{self.protocol.upper()} {text}", component=self.protocol)

    def load_schedule(self, schedule: List[Dict[str, Any]]) -> None:
        self.schedule = sorted(filter(self.accepts, schedule), key=lambda cue: cue.get("time", 0))
        self.reset()
        self._log(f"schedule loaded with {len(self.schedule)} cues")

    def reset(self, seek_time: Optional[float] = None) -> None:
        """Go on from another moment, or from the start. Jumping to a moment does
        not send the cue that is exactly there."""
        self._moment = seek_time or 0.0
        self._next_cue_index = 0
        if seek_time is not None:
            self._next_cue_index = bisect.bisect_right([cue.get("time", 0) for cue in self.schedule], seek_time)
        self._doubt_since = None

    def start_playback(self, video_duration: Optional[float] = None) -> None:
        self.video_duration = video_duration
        self.is_running = True
        self.loop_count = 0
        self.reset()
        self._log("timeline started")

    def stop_playback(self) -> None:
        self.is_running = False
        self._log("timeline stopped")

    def process_cues(self, current_time: float) -> None:
        if not self.is_running or not self.schedule:
            return
        if isinstance(current_time, bool) or not isinstance(current_time, (int, float)):
            return

        length = self.video_duration or 0.0
        moment = current_time % length if length else float(current_time)
        step = moment - self._moment
        if length:  # the short way round: from the last second to the first is forward
            step = (step + length / 2) % length - length / 2
            starts_over = moment < self._moment and step >= 0
        else:
            starts_over = step < -STEP_SECONDS and moment < STEP_SECONDS

        if abs(step) > STEP_SECONDS and (length or not starts_over):
            now = time.monotonic()
            self._doubt_since = self._doubt_since or now
            if now - self._doubt_since < DOUBT_SECONDS:
                return
            if not 0 < step <= CATCH_UP_SECONDS:
                self.reset(moment)
                return
        self._doubt_since = None

        if starts_over:
            self._send_until(length or float("inf"))
            self._next_cue_index = 0
            self.loop_count += 1
            self._log(f"schedule loop #{self.loop_count} started")
        elif step < 0:  # the player is estimated between two readings, and was a bit ahead
            return
        self._send_until(moment)
        self._moment = moment

    def _send_until(self, moment: float) -> None:
        while self._next_cue_index < len(self.schedule):
            cue = self.schedule[self._next_cue_index]
            if cue.get("time", 0) > moment + 0.001:
                break
            self._next_cue_index += 1
            self.send(cue)
