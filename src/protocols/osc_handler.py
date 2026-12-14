#!/usr/bin/env python3
"""OSC output and timeline scheduling for kSync."""

import bisect
from typing import Any, Dict, List, Optional

from core.logger import log_error, log_info, log_warning

try:
    from pythonosc import udp_client
    OSC_AVAILABLE = True
except ImportError:
    OSC_AVAILABLE = False


class OscHandler:
    """Send validated schedule cues to OSC receivers over UDP."""

    def __init__(self, host: str = "127.0.0.1", port: int = 9000):
        self.host = host
        self.port = port
        self.clients: Dict[tuple[str, int], Any] = {}

        if not OSC_AVAILABLE:
            log_warning("python-osc not installed. OSC control disabled.", component="osc")

    def _client_for(self, host: str, port: int) -> Optional[Any]:
        if not OSC_AVAILABLE:
            return None
        key = (host, port)
        if key not in self.clients:
            try:
                self.clients[key] = udp_client.SimpleUDPClient(host, port)
                log_info(f"OSC destination ready: {host}:{port}", component="osc")
            except Exception as exc:
                log_error(f"OSC destination setup failed for {host}:{port}: {exc}", component="osc")
                return None
        return self.clients[key]

    def send_cue(self, cue: Dict[str, Any]) -> bool:
        """Send one validated OSC cue. Returns whether it reached the client API."""
        host = cue.get("host", self.host)
        port = cue.get("port", self.port)
        address = cue.get("address", "/kitchensync/cue")
        args = cue.get("args", [])
        client = self._client_for(host, port)
        if not client:
            return False
        try:
            client.send_message(address, args)
            log_info(f"OSC sent: {host}:{port} {address} {args}", component="osc")
            return True
        except Exception as exc:
            log_error(f"OSC send error: {exc}", component="osc")
            return False


class OscScheduler:
    """Fire OSC-only schedule cues as leader playback time advances.

    This intentionally runs on the leader only. Collaborators receive the full
    schedule for legacy MIDI compatibility, but must never duplicate external
    OSC side effects.
    """

    def __init__(self, osc_handler: OscHandler):
        self.osc_handler = osc_handler
        self.schedule: List[Dict[str, Any]] = []
        self.is_running = False
        self.video_duration: Optional[float] = None
        self.previous_playback_time: Optional[float] = None
        self.last_effective_time: Optional[float] = None
        self.loop_count = 0
        self._next_cue_index = 0

    def load_schedule(self, schedule: List[Dict[str, Any]]) -> None:
        self.schedule = sorted(
            (cue for cue in schedule if cue.get("protocol") == "osc"),
            key=lambda cue: cue.get("time", 0),
        )
        self.reset()
        log_info(f"Loaded OSC schedule with {len(self.schedule)} cues", component="osc")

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
        log_info("Started OSC timeline", component="osc")

    def stop_playback(self) -> None:
        self.is_running = False
        self.previous_playback_time = None
        self.last_effective_time = None
        log_info("Stopped OSC timeline", component="osc")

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
            log_info(f"OSC schedule loop #{self.loop_count} started", component="osc")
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
            self.osc_handler.send_cue(cue)
            self._next_cue_index += 1

        self.previous_playback_time = playback_time
        self.last_effective_time = effective_time
