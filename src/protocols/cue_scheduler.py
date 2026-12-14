#!/usr/bin/env python3
"""Fire the cues of one protocol as the video plays."""

import bisect
from typing import Any, Dict, List, Optional

from core.logger import log_info


class CueScheduler:
    """Sends each cue of its protocol once per loop, through output.send_cue(cue).

    This intentionally runs on the leader only. Collaborators receive the full
    schedule for legacy MIDI compatibility, but must never duplicate external
    side effects.
    """

    def __init__(self, output: Any, protocol: str):
        self.output = output
        self.protocol = protocol
        self.schedule: List[Dict[str, Any]] = []
        self.is_running = False
        self.video_duration: Optional[float] = None
        self.previous_playback_time: Optional[float] = None
        self.last_effective_time: Optional[float] = None
        self.loop_count = 0
        self._next_cue_index = 0

    def _log(self, text: str) -> None:
        log_info(f"{self.protocol.upper()} {text}", component=self.protocol)

    def load_schedule(self, schedule: List[Dict[str, Any]]) -> None:
        self.schedule = sorted(
            (cue for cue in schedule if cue.get("protocol") == self.protocol),
            key=lambda cue: cue.get("time", 0),
        )
        self.reset()
        self._log(f"schedule loaded with {len(self.schedule)} cues")

    def reset(self, seek_time: Optional[float] = None) -> None:
        self._next_cue_index = 0
        if seek_time is not None and self.schedule:
            times = [cue.get("time", 0) for cue in self.schedule]
            # Seeking never auditions the cue already at the playhead.
            self._next_cue_index = bisect.bisect_right(times, seek_time)
        self.previous_playback_time = None
        self.last_effective_time = None

    def start_playback(self, video_duration: Optional[float] = None) -> None:
        self.video_duration = video_duration
        self.is_running = True
        self.loop_count = 0
        self.reset()
        self._log("timeline started")

    def stop_playback(self) -> None:
        self.is_running = False
        self.previous_playback_time = None
        self.last_effective_time = None
        self._log("timeline stopped")

    def process_cues(self, current_time: float) -> None:
        if not self.is_running or not self.schedule:
            return
        if isinstance(current_time, bool) or not isinstance(current_time, (int, float)):
            return

        playback_time = float(current_time)
        if self.video_duration and self.video_duration > 0:
            effective_time = playback_time % self.video_duration
            loop_detected = self.previous_playback_time is not None and (
                playback_time + 0.5 < self.previous_playback_time
                or int(playback_time // self.video_duration) > self.loop_count
            )
        else:
            effective_time = playback_time
            loop_detected = (
                self.previous_playback_time is not None
                and playback_time + 0.5 < self.previous_playback_time
            )

        if loop_detected:
            self.loop_count += 1
            self.reset()
            self.previous_playback_time = playback_time
            self.last_effective_time = effective_time
            self._log(f"schedule loop #{self.loop_count} started")
            return

        if self.last_effective_time is not None and effective_time < self.last_effective_time:
            self.reset(effective_time)
            self.previous_playback_time = playback_time
            self.last_effective_time = effective_time
            return

        while self._next_cue_index < len(self.schedule):
            cue = self.schedule[self._next_cue_index]
            if cue.get("time", 0) > effective_time:
                break
            self.output.send_cue(cue)
            self._next_cue_index += 1

        self.previous_playback_time = playback_time
        self.last_effective_time = effective_time
