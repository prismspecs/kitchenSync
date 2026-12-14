#!/usr/bin/env python3
"""Contracts for portable schedule cues and leader-only OSC timeline output."""

import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from core.schedule import Schedule, ScheduleError, validate_schedule, validate_schedule_cues
from protocols.cue_scheduler import CueScheduler
from protocols.midi_handler import MidiScheduler
from protocols.dmx_handler import DmxOutput, Universe, art_dmx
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


class TestDmxCues(unittest.TestCase):
    def check(self, **keys):
        return validate_schedule_cues([{"time": 1, "protocol": "dmx", "channel": 10, "values": [255], **keys}])[0]

    def test_what_is_left_out_means_every_box_universe_0_at_once(self):
        cue = self.check()
        self.assertEqual((cue["host"], cue["universe"], cue["fade"]), ("", 0, 0))

    def test_impossible_cues_are_refused(self):
        self.check(channel=510, values=[1, 2, 3], fade=2.5, host="10.0.0.5", universe=32767)
        for wrong in (
            {"channel": 0}, {"channel": 513}, {"channel": True}, {"channel": 511, "values": [1, 2, 3]},
            {"values": []}, {"values": [256]}, {"values": [-1]}, {"values": [1.5]}, {"values": 255}, {"values": [True]},
            {"fade": -1}, {"fade": "2"}, {"universe": -1}, {"universe": 32768}, {"host": "lights"}, {"host": 5},
        ):
            with self.subTest(wrong), self.assertRaises(ScheduleError):
                self.check(**wrong)


class TestLayers(unittest.TestCase):
    LAYERS = [{"name": "Motor", "protocol": "midi"}, {"name": "Lights", "protocol": "dmx", "muted": True}]
    CUES = [
        {"time": 1.0, "type": "note_on", "note": 60, "velocity": 127, "lane": "Motor"},
        {"time": 2.0, "protocol": "dmx", "channel": 1, "values": [255], "lane": "Lights"},
        {"time": 3.0, "type": "note_off", "note": 60},
    ]

    def test_a_list_of_cues_has_no_layers(self):
        self.assertEqual(validate_schedule(self.CUES[:1]), (None, self.CUES[:1]))
        self.assertEqual(validate_schedule({"layers": self.LAYERS, "cues": []}), (self.LAYERS, []))

    def test_layers_need_different_names_and_a_known_protocol(self):
        for wrong in (
            [{"name": "", "protocol": "osc"}], [{"protocol": "osc"}], [{"name": "A", "protocol": "smoke"}], ["A"], "A",
            [{"name": "A", "protocol": "osc"}, {"name": "A", "protocol": "dmx"}],
            [{"name": "A", "protocol": "osc", "muted": "yes"}],
        ):
            with self.subTest(wrong), self.assertRaises(ScheduleError):
                validate_schedule({"layers": wrong, "cues": []})

    def test_a_file_with_layers_is_read_and_written_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "schedule.json")
            path.write_text(json.dumps({"layers": self.LAYERS, "cues": self.CUES}))
            with patch.object(Schedule, "_try_load_from_usb", lambda self: False):
                schedule = Schedule(str(path))
                schedule.remove_cue(0)
                schedule.save_schedule()
                again = Schedule(str(path))
        self.assertEqual(again.layers, self.LAYERS)
        self.assertEqual(again.cues, self.CUES[1:])

    def test_cues_of_a_switched_off_layer_are_not_sent(self):
        with patch.object(Schedule, "load_schedule", lambda self: None):
            schedule = Schedule()
        schedule._take({"layers": self.LAYERS, "cues": self.CUES})
        self.assertEqual(schedule.active_cues(), [self.CUES[0], self.CUES[2]])
        self.assertEqual(len(schedule.get_cues()), 3)


class TestDmxOutput(unittest.TestCase):
    def test_the_packet_is_what_the_art_net_standard_asks_for(self):
        packet = art_dmx(0x0102, 7, bytes([9, 8]))
        self.assertEqual(packet, b"Art-Net\x00\x00\x50\x00\x0e\x07\x00\x02\x01\x00\x02\x09\x08")

    def test_a_fade_starts_from_the_value_the_light_has(self):
        universe = Universe()
        universe.change(3, [200], 0, now=0)
        universe.change(3, [0], 4, now=10)
        universe.settle(11)
        self.assertEqual(universe.values[2], 150)
        universe.change(3, [250], 1, now=11)  # another cue takes over halfway
        universe.settle(11.5)
        self.assertEqual(universe.values[2], 200)
        universe.settle(99)
        self.assertEqual((universe.values[2], universe.fades), (250, {}))
        self.assertEqual(universe.values[3], 0)

    def test_values_arrive_and_are_repeated(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as box:
            box.bind(("127.0.0.1", 0))
            box.settimeout(3)
            output = DmxOutput(port=box.getsockname()[1])
            self.addCleanup(output.close)
            cue = {"protocol": "dmx", "host": "127.0.0.1", "universe": 0, "channel": 5, "values": [255, 0, 7], "fade": 0}
            self.assertTrue(output.send_cue(cue))
            first, second = box.recv(1024), box.recv(1024)
            self.assertEqual(first[18 + 4:18 + 8], bytes([255, 0, 7, 0]))
            self.assertEqual(len(first), 18 + 512)
            self.assertEqual(first[18:], second[18:])
            self.assertNotEqual(first[12], second[12], "boxes ignore a packet that looks old")

            output.forget_others([cue])
            self.assertEqual(len(output._universes), 1)
            output.forget_others([])
            self.assertEqual(len(output._universes), 0)


class TestCueTiming(unittest.TestCase):
    """A film of 10 s with a cue every second, named after its moment."""

    def make(self, length=10.0, times=range(0, 10)):
        self.sent, self.now = [], 0.0
        scheduler = CueScheduler(SimpleNamespace(send_cue=lambda cue: self.sent.append(cue["time"])), "osc")
        scheduler.load_schedule([{"time": time, "protocol": "osc"} for time in times])
        scheduler.start_playback(length)
        clock = patch("protocols.cue_scheduler.time.monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        return scheduler

    def play(self, scheduler, start, end, step=0.02):
        for tick in range(round((end - start) / step)):
            self.now += step
            scheduler.process_cues(start + tick * step)

    def test_every_loop_sends_every_cue_once(self):
        scheduler = self.make(times=[0, 5, 9.99, 10.0])
        for _ in range(3):
            self.play(scheduler, 0.01, 10.0)
        self.assertEqual(self.sent, [0, 5, 9.99, 10.0, 0, 5, 9.99, 10.0, 0, 5, 9.99])

    def test_a_wrong_position_near_the_end_sends_nothing(self):
        """The player once said 0:00 for a tenth of a second, a second before the
        end. Then every cue of the film was sent at once."""
        scheduler = self.make()
        self.play(scheduler, 0, 8.5)
        self.play(scheduler, 0, 0.1)
        self.play(scheduler, 8.6, 10)
        self.play(scheduler, 0, 0.5)
        self.assertEqual(self.sent, [*range(10), 0])

    def test_an_estimate_past_the_end_does_not_start_the_film_twice(self):
        scheduler = self.make()
        self.play(scheduler, 0, 9.98)
        for position in (9.99, 10.03, 9.98, 10.04, 0.02, 0.06):
            scheduler.process_cues(position)
        self.assertEqual(self.sent, [*range(10), 0])

    def test_a_held_up_player_sends_its_cues_late(self):
        scheduler = self.make()
        self.play(scheduler, 0, 2.5)
        self.play(scheduler, 5.5, 6.5)
        self.assertEqual(self.sent, list(range(7)))

    def test_joining_in_the_middle_does_not_send_what_was_missed(self):
        scheduler = self.make(length=100.0, times=[0, 5, 50, 60])
        self.play(scheduler, 58, 61)
        self.assertEqual(self.sent, [60])

    def test_the_old_position_after_a_jump_sends_nothing(self):
        scheduler = self.make()
        self.play(scheduler, 0, 8.5)
        self.sent.clear()
        scheduler.reset(2.0)
        self.play(scheduler, 8.5, 8.6)  # until the player has arrived
        self.play(scheduler, 2.0, 4.5)
        self.assertEqual(self.sent, [3, 4])

    def test_without_a_known_length(self):
        scheduler = self.make(length=0.0)
        self.play(scheduler, 0, 9.5)
        scheduler.process_cues(9.47)
        self.play(scheduler, 0, 1.5)
        self.assertEqual(self.sent, [*range(10), 0, 1])


class TestMidiScheduler(unittest.TestCase):
    def test_midi_cues_go_to_the_box_and_old_commands_are_cleared_at_the_start(self):
        box = MagicMock()
        scheduler = MidiScheduler(box)
        cues = [{"time": 0.0, "note": 60, "velocity": 127}, {"time": 0.1, "protocol": "osc"}]
        scheduler.load_schedule(cues)
        scheduler.start_playback(10.0)
        box.midi_out.flush_buffers.assert_called()
        scheduler.process_cues(0.2)
        box.send_cue_message.assert_called_once_with(cues[0])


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
