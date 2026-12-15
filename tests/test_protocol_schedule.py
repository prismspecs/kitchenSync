#!/usr/bin/env python3
"""Contracts for portable schedule cues and leader-only OSC timeline output."""

import json
import socket
import sys
import threading
import time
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
from protocols.midi_handler import MidiScheduler, find_serial_port
from protocols.dmx_handler import DmxOutput, Universe, art_dmx, enttec_pro_dmx, find_usb_dmx_port, usb_dmx_device_paths
from protocols.osc_handler import OscScheduler
from protocols.wiz_handler import WizOutput, WizScheduler, blend, kelvin_to_rgb, params_for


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

    def test_enttec_pro_frame_matches_the_usb_pro_api(self):
        self.assertEqual(enttec_pro_dmx(bytes([9, 8])), b"\x7e\x06\x03\x00\x00\x09\x08\xe7")
        full = enttec_pro_dmx(bytes(512))
        self.assertEqual(len(full), 518)
        self.assertEqual(full[:5], b"\x7e\x06\x01\x02\x00")
        self.assertEqual(full[-1:], b"\xe7")

    def test_usb_dmx_detection_matches_pro_boxes_and_midi_skips_them(self):
        by_id = [
            "/dev/serial/by-id/usb-Arduino__www.arduino.cc__0043_5573-if00",
            "/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0",
            "/dev/serial/by-id/usb-ENTTEC_Open_DMX_1234-if00-port0",
        ]
        real_paths = {
            by_id[0]: "/dev/ttyACM0",
            by_id[1]: "/dev/ttyUSB0",
            by_id[2]: "/dev/ttyUSB2",
            "/dev/ttyUSB0": "/dev/ttyUSB0",
            "/dev/ttyUSB1": "/dev/ttyUSB1",
            "/dev/ttyACM0": "/dev/ttyACM0",
        }
        def fake_glob(pattern):
            return {
                "/dev/serial/by-id/*": by_id,
                "/dev/ttyACM*": ["/dev/ttyACM0"],
                "/dev/ttyUSB*": ["/dev/ttyUSB0", "/dev/ttyUSB1"],
            }.get(pattern, [])

        with patch("glob.glob", side_effect=fake_glob), \
                patch("os.path.realpath", side_effect=lambda p: real_paths.get(p, p)):
            self.assertEqual(find_usb_dmx_port(), by_id[1])
            self.assertEqual(usb_dmx_device_paths(), {"/dev/ttyUSB0"})
            self.assertEqual(find_serial_port(), "/dev/ttyACM0")

        with patch("glob.glob", side_effect=lambda p: {
            "/dev/serial/by-id/*": by_id,
            "/dev/ttyACM*": [],
            "/dev/ttyUSB*": ["/dev/ttyUSB0", "/dev/ttyUSB1"],
        }.get(p, [])), patch("os.path.realpath", side_effect=lambda p: real_paths.get(p, p)):
            self.assertEqual(find_serial_port(), "/dev/ttyUSB1")

        with patch("glob.glob", side_effect=lambda p: {
            "/dev/serial/by-id/*": by_id,
            "/dev/ttyACM*": [],
            "/dev/ttyUSB*": ["/dev/ttyUSB0"],
        }.get(p, [])), patch("os.path.realpath", side_effect=lambda p: real_paths.get(p, p)):
            self.assertIsNone(find_serial_port())

        with patch("glob.glob", return_value=["/dev/serial/by-id/usb-DMXking.com_ultraDMX_Micro_6012-if00-port0"]):
            self.assertIsNotNone(find_usb_dmx_port())

    def test_usb_dmx_writes_frames_repeats_fades_and_skips_unicast_or_other_universes(self):
        class FakeSerial:
            def __init__(self):
                self.written = []
                self.closed = False

            def write(self, data):
                self.written.append(data)

            def close(self):
                self.closed = True

        opened = []

        def open_serial(port, baud, **kwargs):
            handle = FakeSerial()
            opened.append((port, baud, handle))
            return handle

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as box:
            box.bind(("127.0.0.1", 0))
            output = DmxOutput(port=box.getsockname()[1], open_serial=open_serial)
            self.addCleanup(output.close)
            with patch("protocols.dmx_handler.find_usb_dmx_port", return_value="/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0"):
                # Unicast or universe != 0 goes to Art-Net only, never USB.
                self.assertTrue(output.send_cue({"protocol": "dmx", "host": "127.0.0.1", "universe": 0, "channel": 1, "values": [99], "fade": 0}))
                output.send_cue({"protocol": "dmx", "host": "", "universe": 1, "channel": 1, "values": [88], "fade": 0})
                self.assertEqual(opened, [])

                # Empty host + universe 0 writes the ENTTEC Pro frame to USB and keeps repeating fades.
                self.assertTrue(output.send_cue({"protocol": "dmx", "host": "", "universe": 0, "channel": 3, "values": [255, 0, 12], "fade": 0.08}))
                time.sleep(0.15)
                self.assertEqual(len(opened), 1)
                self.assertEqual(opened[0][0], "/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0")
                self.assertEqual(opened[0][1], 57600)
                frames = opened[0][2].written
                self.assertGreaterEqual(len(frames), 2)
                self.assertEqual(len(frames[-1]), 518)
                self.assertEqual(frames[-1][5 + 2:5 + 5], bytes([255, 0, 12]))
            output.close()
            self.assertTrue(opened[0][2].closed)

    def test_usb_dmx_reports_dialout_permission_and_recovers_after_disconnect(self):
        handles = []

        def open_perm(port, baud, **kwargs):
            raise PermissionError(13, "Permission denied", port)

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as box:
            box.bind(("127.0.0.1", 0))
            output = DmxOutput(port=box.getsockname()[1], open_serial=open_perm)
            self.addCleanup(output.close)
            with patch("protocols.dmx_handler.find_usb_dmx_port", return_value="/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0"), \
                    patch("protocols.dmx_handler.EVERYBODY", "127.0.0.1"):
                # Even though Art-Net UDP succeeds locally, a broken USB box must report failure.
                self.assertFalse(output.send_cue({"protocol": "dmx", "host": "", "universe": 0, "channel": 1, "values": [255], "fade": 0}))
                self.assertIn("dialout", output.last_error)

        def open_flaky(port, baud, **kwargs):
            handle = MagicMock()
            if not handles:
                handle.write.side_effect = OSError("Device disconnected")
            handles.append(handle)
            return handle

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as box:
            box.bind(("127.0.0.1", 0))
            output = DmxOutput(port=box.getsockname()[1], open_serial=open_flaky)
            self.addCleanup(output.close)
            with patch("protocols.dmx_handler.find_usb_dmx_port", return_value="/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0"), \
                    patch("protocols.dmx_handler.EVERYBODY", "127.0.0.1"):
                cue = {"protocol": "dmx", "host": "", "universe": 0, "channel": 1, "values": [255], "fade": 0}
                self.assertFalse(output.send_cue(cue))
                handles[0].close.assert_called()
                self.assertTrue(output.send_cue(cue))
                self.assertEqual(len(handles), 2)
                self.assertEqual(output.last_error, "")


class TestWizCues(unittest.TestCase):
    def check(self, **keys):
        return validate_schedule_cues([{"time": 1, "protocol": "wiz", "color": "#FF3300", **keys}])[0]

    def test_each_kind_of_look_is_accepted_and_the_rest_filled_in(self):
        cue = self.check()
        self.assertEqual((cue["color"], cue["bulbs"], cue["brightness"], cue["fade"]), ("#ff3300", [], 100, 0))
        for look in ({"white": 2200}, {"white": 6500}, {"scene": 1}, {"scene": 32}, {"color": "#000000"}):
            with self.subTest(look):
                keys = {"color": None, **look}
                keys = {key: value for key, value in keys.items() if value is not None}
                cue = validate_schedule_cues([{"time": 1, "protocol": "wiz", **keys}])[0]
                self.assertEqual((cue["brightness"], cue["fade"]), (100, 0))
        self.assertEqual(self.check(brightness=0, fade=3600, bulbs=[])["brightness"], 0)

    def test_mac_addresses_are_written_the_same_way(self):
        cue = self.check(bulbs=["D8:A0:11:00:D1:28", "d8-a0-11-00-fc-98"])
        self.assertEqual(cue["bulbs"], ["d8a01100d128", "d8a01100fc98"])

    def test_impossible_cues_are_refused_in_a_sentence(self):
        for wrong in (
            {"color": "red"}, {"color": "#ff33"}, {"color": 5}, {"white": 2199}, {"white": 6501}, {"white": 2700.5},
            {"white": True}, {"scene": 0}, {"scene": 33}, {"scene": "5"}, {"brightness": -1}, {"brightness": 101},
            {"brightness": 50.5}, {"brightness": True}, {"fade": -1}, {"fade": 3601}, {"fade": "2"},
            {"bulbs": "d8a01100d128"}, {"bulbs": ["d8a01100d12"]}, {"bulbs": [5]}, {"bulbs": ["zz a01100d128"]},
            {"bulbs": ["d8a01100d128", "D8:A0:11:00:D1:28"]}, {"bulbs": ["%012x" % number for number in range(33)]},
            {"white": 2700}, {"scene": 5},  # two looks
        ):
            with self.subTest(wrong), self.assertRaisesRegex(ScheduleError, "^Bulbs cue 1 "):
                self.check(**wrong)
        with self.assertRaisesRegex(ScheduleError, "Bulbs cue 3 needs a colour, a white or a scene"):
            validate_schedule_cues([{"time": 0, "protocol": "osc", "address": "/a"}] * 2 + [{"time": 1, "protocol": "wiz"}])

    def test_a_layer_may_name_its_bulbs(self):
        macs = ["d8a01100d128", "D8-A0-11-00-FC-98"]
        layers = validate_schedule({"layers": [{"name": "Hall", "protocol": "wiz", "bulbs": macs}, {"name": "All", "protocol": "wiz"}], "cues": []})[0]
        self.assertEqual(layers[0]["bulbs"], ["d8a01100d128", "d8a01100fc98"])
        for wrong in ("d8a01100d128", ["nonsense"], ["d8a01100d128"] * 2, ["%012x" % number for number in range(33)]):
            with self.subTest(wrong), self.assertRaisesRegex(ScheduleError, "^Layer Hall needs its bulbs"):
                validate_schedule({"layers": [{"name": "Hall", "protocol": "wiz", "bulbs": wrong}], "cues": []})


class FakeBulb:
    """A bulb on 127.0.0.1 that answers like a real one, and writes down what it is sent."""

    def __init__(self, mac="d8a01100d128", refuses=False, silent=False):
        self.mac, self.refuses, self.silent = mac, refuses, silent
        self.received = []
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(0.1)
        self.port = self.socket.getsockname()[1]
        self.running = True
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while self.running:
            try:
                data, address = self.socket.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            message = json.loads(data)
            self.received.append(message)
            if self.silent:
                continue
            method = message["method"]
            if method == "getPilot":
                result = {"mac": self.mac, "rssi": -60, "state": True, "sceneId": 0, "temp": 2700, "dimming": 80, "r": 0, "g": 80, "b": 255}
            elif method == "getSystemConfig":
                result = {"mac": self.mac, "moduleName": "ESP24_SHRGBW_01"}
            else:
                result = {"success": True}
            answer = {"method": method, "id": message["id"], "env": "pro"}
            if method == "setPilot" and self.refuses:
                answer["error"] = {"code": -32602, "message": "Invalid params"}
            else:
                answer["result"] = result
            self.socket.sendto(json.dumps(answer).encode(), address)

    def sets(self):
        return [message["params"] for message in self.received if message["method"] == "setPilot"]

    def close(self):
        self.running = False
        self.thread.join()
        self.socket.close()


class TestWizOutput(unittest.TestCase):
    def make(self, **keys):
        for name in ("ANSWER_SECONDS", "LOOK_FOR_SECONDS"):  # a bulb on this computer answers at once
            patcher = patch(f"protocols.wiz_handler.{name}", 0.2)
            patcher.start()
            self.addCleanup(patcher.stop)
        bulb = FakeBulb(**keys)
        self.addCleanup(bulb.close)
        output = WizOutput(port=bulb.port, broadcast_addresses=["127.0.0.1"])
        self.addCleanup(output.close)
        return bulb, output

    def wait_until(self, done):
        """Wait for something a thread does, as long as a slow computer needs."""
        deadline = time.monotonic() + 5
        while not done() and time.monotonic() < deadline:
            time.sleep(0.02)

    def cue(self, **keys):
        look = {} if "scene" in keys or "white" in keys else {"color": "#0050ff"}
        return validate_schedule_cues([{"time": 0, "protocol": "wiz", **look, **keys}])[0]

    def test_find_lists_the_bulbs_that_answer(self):
        bulb, output = self.make()
        self.assertEqual(
            output.find(0.3),
            [{"mac": "d8a01100d128", "host": "127.0.0.1", "model": "ESP24_SHRGBW_01", "on": True}],
        )

    def test_a_colour_cue_is_one_setpilot(self):
        bulb, output = self.make()
        output.find(0.2)
        self.assertTrue(output.send_cue(self.cue(color="#ff3300", brightness=60)))
        time.sleep(0.1)
        self.assertEqual(bulb.sets(), [{"state": True, "dimming": 60, "r": 255, "g": 51, "b": 0}])
        ids = [message["id"] for message in bulb.received]
        self.assertEqual(len(set(ids)), len(ids), "every packet has its own id")

    def test_white_and_scene_cues(self):
        bulb, output = self.make()
        output.find(0.2)
        output.send_cue({"protocol": "wiz", "bulbs": [], "white": 2700, "brightness": 90})
        output.send_cue({"protocol": "wiz", "bulbs": [], "scene": 5, "brightness": 80})
        time.sleep(0.1)
        self.assertEqual(bulb.sets(), [{"state": True, "dimming": 90, "temp": 2700}, {"state": True, "dimming": 80, "sceneId": 5}])

    def test_brightness_0_is_off_and_a_low_one_is_the_bulbs_lowest(self):
        bulb, output = self.make()
        output.find(0.2)
        output.send_cue(self.cue(brightness=0))
        output.send_cue(self.cue(brightness=5))
        output.send_cue(self.cue(color="#000000"))
        time.sleep(0.1)
        self.assertEqual([params.get("state") for params in bulb.sets()], [False, True, False])
        self.assertEqual(bulb.sets()[1]["dimming"], 10)

    def test_a_fade_goes_in_steps_and_ends_on_the_target(self):
        bulb, output = self.make()
        output.find(0.2)  # the bulb says it is blue at 80 %
        output.send_cue(self.cue(color="#ff0000", brightness=40, fade=0.3))
        self.wait_until(lambda: bulb.sets() and bulb.sets()[-1].get("r") == 255)
        sets = bulb.sets()
        self.assertGreaterEqual(len(sets), 4)
        self.assertEqual(sets[-1], {"state": True, "dimming": 40, "r": 255, "g": 0, "b": 0})
        reds = [params["r"] for params in sets]
        self.assertEqual(reds, sorted(reds))
        self.assertLess(reds[0], 255)

    def test_a_fade_in_a_scene_changes_only_the_brightness(self):
        bulb, output = self.make()
        output.find(0.2)
        output.send_cue(self.cue(scene=5, brightness=100))
        output.send_cue(self.cue(scene=5, brightness=30, fade=0.3))
        self.wait_until(lambda: bulb.sets() and bulb.sets()[-1] == {"dimming": 30})
        sets = bulb.sets()
        self.assertEqual(sets[0]["sceneId"], 5)
        self.assertGreaterEqual(len(sets), 4)
        for params in sets[1:]:
            self.assertEqual(list(params), ["dimming"])
        self.assertEqual(sets[-1], {"dimming": 30})

    def test_a_bulb_that_was_not_found_gets_the_look_when_it_answers(self):
        bulb, output = self.make()
        self.assertTrue(output.send_cue(self.cue(bulbs=["d8a01100d128"], color="#ff0000")))
        self.assertEqual(bulb.sets(), [])  # no address yet, and no waiting for one
        output._probe()
        time.sleep(0.3)
        self.assertEqual(bulb.sets(), [{"state": True, "dimming": 100, "r": 255, "g": 0, "b": 0}])

    def test_try_cue_says_who_answered_and_who_did_not(self):
        bulb, output = self.make()
        self.assertEqual(output.try_cue(self.cue()), (["d8a01100d128"], [], False))
        self.assertEqual(output.try_cue(self.cue(bulbs=["d8a01100d128", "aaaaaaaaaaaa"])), (["d8a01100d128"], ["aaaaaaaaaaaa"], False))

    def test_try_cue_notices_a_refusal(self):
        bulb, output = self.make(refuses=True)
        self.assertEqual(output.try_cue(self.cue()), ([], [], True))

    def test_try_cue_with_nothing_on_the_network(self):
        bulb, output = self.make(silent=True)
        self.assertEqual(output.try_cue(self.cue()), ([], [], False))
        self.assertEqual(output.try_cue(self.cue(bulbs=["d8a01100d128"])), ([], ["d8a01100d128"], False))

    def test_blink_turns_the_bulb_off_and_on_twice_and_leaves_its_look(self):
        bulb, output = self.make()
        with patch("protocols.wiz_handler.BLINK_SECONDS", 0.02):
            self.assertTrue(output.blink("d8a01100d128"))
        states = [params["state"] for params in bulb.sets() if "state" in params]
        self.assertEqual(states, [False, True, False, True])
        self.assertEqual(bulb.sets()[-1], {"state": True, "dimming": 80, "r": 0, "g": 80, "b": 255})

    def test_blink_of_a_bulb_that_is_not_there(self):
        bulb, output = self.make(silent=True)
        with patch("protocols.wiz_handler.BLINK_SECONDS", 0.02):
            self.assertFalse(output.blink("d8a01100d128"))


class TestWizLooks(unittest.TestCase):
    def test_a_fade_from_off_keeps_the_target_colour_and_one_to_off_the_old(self):
        red, black = ("color", (255, 0, 0), 100), ("color", (0, 0, 0), 0)
        self.assertEqual(blend(black, red, 0.5), ("color", (255, 0, 0), 50))
        self.assertEqual(blend(red, ("white", 2700, 0), 0.5), ("color", (255, 0, 0), 50))

    def test_colours_and_whites_mix(self):
        self.assertEqual(blend(("color", (0, 0, 100), 100), ("color", (100, 0, 0), 100), 0.5), ("color", (50, 0, 50), 100))
        self.assertEqual(blend(("white", 2200, 100), ("white", 6500, 100), 0.5), ("white", 4350, 100))
        self.assertEqual(blend(("white", 6500, 100), ("color", (0, 0, 255), 100), 0.5)[0], "color")
        self.assertEqual(kelvin_to_rgb(2700)[0], 255)
        self.assertEqual(kelvin_to_rgb(6500), (255, 254, 250))

    def test_a_scene_does_not_mix(self):
        self.assertEqual(blend(("color", (255, 0, 0), 100), ("scene", 5, 40), 0.25), ("scene", 5, 85))
        self.assertEqual(blend(("scene", 5, 100), ("scene", 5, 0), 0.5), ("scene", 5, 50))
        self.assertEqual(params_for(("scene", 5, 50), {"state": True, "sceneId": 5}), {"dimming": 50})
        self.assertEqual(params_for(("scene", 5, 50), {"state": True, "sceneId": 6}), {"state": True, "dimming": 50, "sceneId": 5})

    def test_scheduler_takes_only_bulbs_cues(self):
        sent = []
        scheduler = WizScheduler(SimpleNamespace(send_cue=sent.append))
        scheduler.load_schedule([{"time": 0, "protocol": "wiz"}, {"time": 0, "protocol": "dmx"}])
        self.assertEqual(len(scheduler.schedule), 1)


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
