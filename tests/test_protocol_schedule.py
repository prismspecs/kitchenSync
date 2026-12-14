#!/usr/bin/env python3
"""Contracts for portable schedule cues and leader-only OSC timeline output."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from core.schedule import ScheduleError, validate_schedule_cues
from protocols.osc_handler import OscScheduler


class RecordingOsc:
    def __init__(self):
        self.sent = []

    def send_cue(self, cue):
        self.sent.append(cue)
        return True


class TestScheduleValidation(unittest.TestCase):
    def test_osc_and_legacy_midi_cues_are_sorted_and_preserved(self):
        cues = validate_schedule_cues([
            {"time": 4, "protocol": "osc", "host": "10.0.0.5", "port": 9000,
             "address": "/lights/scene", "args": [2, "go"]},
            {"time": 1, "type": "note_on", "channel": 1, "note": 60, "velocity": 127},
        ])

        self.assertEqual([cue["time"] for cue in cues], [1.0, 4.0])
        self.assertNotIn("protocol", cues[0])
        self.assertEqual(cues[1]["address"], "/lights/scene")

    def test_osc_cues_reject_unsafe_destinations_and_arguments(self):
        base = {"time": 1, "protocol": "osc", "host": "127.0.0.1", "port": 9000,
                "address": "/cue", "args": []}
        for key, value in (("address", "not-an-osc-address"), ("port", 0), ("args", {"not": "a list"})):
            cue = dict(base)
            cue[key] = value
            with self.assertRaises(ScheduleError):
                validate_schedule_cues([cue])


class TestOscScheduler(unittest.TestCase):
    def test_only_osc_cues_fire_once_as_playback_advances(self):
        output = RecordingOsc()
        scheduler = OscScheduler(output)
        scheduler.load_schedule([
            {"time": 0.0, "protocol": "osc", "address": "/start", "args": []},
            {"time": 1.0, "protocol": "osc", "address": "/one", "args": [1]},
            {"time": 0.5, "type": "note_on", "note": 60, "velocity": 127},
        ])
        scheduler.start_playback(video_duration=10.0)

        scheduler.process_cues(0.05)
        scheduler.process_cues(0.7)
        scheduler.process_cues(1.1)
        scheduler.process_cues(1.4)

        self.assertEqual([cue["address"] for cue in output.sent], ["/start", "/one"])

    def test_seek_skips_the_cue_at_the_new_playhead(self):
        output = RecordingOsc()
        scheduler = OscScheduler(output)
        scheduler.load_schedule([
            {"time": 1.0, "protocol": "osc", "address": "/one", "args": []},
            {"time": 2.0, "protocol": "osc", "address": "/two", "args": []},
        ])
        scheduler.start_playback(video_duration=10.0)
        scheduler.reset(1.0)

        scheduler.process_cues(1.1)
        scheduler.process_cues(2.1)

        self.assertEqual([cue["address"] for cue in output.sent], ["/two"])


if __name__ == "__main__":
    unittest.main()
