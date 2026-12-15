#!/usr/bin/env python3
"""What a leader does with Play, Stop, saved settings and cue outputs."""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

sys.modules.setdefault("gi", MagicMock())
sys.modules.setdefault("gi.repository", MagicMock())

import leader
from config.manager import CONFIG_ROLE_KEYS, EDITABLE_CONFIG_FIELDS
from video.driver import PlayerState

ANY_ADDRESS = ("192.168.1.2", 5006)


def make_leader(state=PlayerState.PLAYING, running=True):
    node = leader.LeaderPi.__new__(leader.LeaderPi)
    node._transport_lock = threading.RLock()
    node.config = SimpleNamespace(device_id="long-wall")
    node.system_state = SimpleNamespace(is_running=running)
    node.video_path = "media/film.mp4"
    node.video_player = SimpleNamespace(get_state=lambda: state)
    node.start_system = MagicMock()
    node.stop_system = MagicMock()
    return node


class TestPlayAndStop(unittest.TestCase):
    def test_play_while_playing_leaves_the_show_alone(self):
        node = make_leader()
        node._handle_play_request()
        node.stop_system.assert_not_called()

    def test_play_restarts_when_running_without_a_playing_video(self):
        """The leader once answered Play with "already running" while the
        screen stayed dark."""
        node = make_leader(state=PlayerState.ERROR)
        with patch.object(leader.time, "sleep"):
            node._handle_play_request()
        node.stop_system.assert_called_once()
        node.start_system.assert_called_once()

    def test_own_broadcasts_are_not_requests(self):
        """A leader hears its own start and stop. A late echo of its own stop
        must not end the show it has just restarted."""
        node = make_leader()
        node._handle_start({"type": "start", "leader_id": "long-wall"}, ANY_ADDRESS)
        node._handle_stop({"type": "stop", "leader_id": "long-wall"}, ANY_ADDRESS)
        node.start_system.assert_not_called()
        node.stop_system.assert_not_called()

        node._handle_stop({"type": "stop"}, ANY_ADDRESS)
        node.stop_system.assert_called_once()

    def test_playing_means_a_video_is_really_playing(self):
        self.assertTrue(make_leader()._is_playing())
        self.assertFalse(make_leader(running=False)._is_playing())
        self.assertFalse(make_leader(state=PlayerState.ERROR)._is_playing())
        without_video = make_leader()
        without_video.video_path = None
        self.assertFalse(without_video._is_playing())


class TestFilmPosition(unittest.TestCase):
    """What the web UI draws its playhead from."""

    def film_report(self, position=12.3456, duration=33.33, **kwargs):
        node = make_leader(**kwargs)
        node.video_player.get_position = lambda: position
        node.video_player.get_duration = lambda: duration
        node.video_player.display_positions = lambda: {}
        report = node._film_report()
        self.assertEqual(report.pop("display_positions"), {})
        return report

    def test_a_playing_film_reports_where_it_is(self):
        self.assertEqual(self.film_report(), {"position": 12.346, "duration": 33.33})

    def test_a_later_loop_counts_from_the_start_of_the_film(self):
        self.assertEqual(self.film_report(position=70.0, duration=30.0)["position"], 10.0)

    def test_a_stopped_film_has_a_length_but_no_position(self):
        self.assertEqual(self.film_report(running=False), {"position": None, "duration": 33.33})

    def test_unknown_values_are_none_not_zero(self):
        self.assertEqual(self.film_report(position=None, duration=0.0), {"position": None, "duration": None})

    def test_a_player_error_never_silences_the_announcement(self):
        node = make_leader()
        node.video_player.display_positions = lambda: {}
        node.video_player.get_duration = MagicMock(side_effect=RuntimeError)
        self.assertEqual(node._film_report(), {"position": None, "duration": None, "display_positions": {}})


class TestDisplays(unittest.TestCase):
    """Choosing a film for one display must reach the player, so it restarts
    kSync. Both settings must survive the save."""

    def save(self, updates, text="[KITCHENSYNC]\nrole = leader\nvideo_file = film.mp4\n"):
        with tempfile.TemporaryDirectory() as folder, patch.object(leader.os, "execv") as restart, \
                patch.object(leader.time, "sleep"):
            before = os.getcwd()
            os.chdir(folder)
            try:
                Path("ksync.ini").write_text(text)
                node = make_leader()
                node.config = leader.ConfigManager("ksync.ini")
                node.command_manager = MagicMock()
                node._handle_config_update({"updates": updates}, ANY_ADDRESS)
                saved = leader.ConfigManager("ksync.ini")
            finally:
                os.chdir(before)
        return saved, restart.called

    def test_a_film_for_one_display_is_saved_and_starts(self):
        saved, restarted = self.save({"display_mode": "separate", "display_films": '{"DP-1": "50% left.mp4"}'})
        self.assertTrue(restarted)
        self.assertEqual(saved.display_mode, "separate")
        self.assertEqual(saved.display_films, {"DP-1": "50% left.mp4"})
        self.assertEqual(saved.video_file, "film.mp4")

    def test_saving_the_same_again_does_not_interrupt_the_film(self):
        _, restarted = self.save({"display_mode": "mirror", "display_films": "{}"})
        self.assertFalse(restarted)

    def test_both_roles_keep_the_settings(self):
        for role in ("leader", "collaborator"):
            self.assertLessEqual({"display_mode", "display_films", "display_loop"}, CONFIG_ROLE_KEYS[role])

    def test_films_of_different_length_start_over_together_unless_told_otherwise(self):
        saved, restarted = self.save({"display_loop": "together"})
        self.assertEqual((saved.display_loop, restarted), ("together", False))
        saved, restarted = self.save({"display_loop": "alone"})
        self.assertEqual((saved.display_loop, restarted), ("alone", True))


class InlineThread:
    """Runs its work at once, so that a test sees the result."""

    def __init__(self, target, args=(), daemon=None):
        self.start = lambda: target(*args)


class TestSchedule(unittest.TestCase):
    """Layers and cues on their way into the leader."""

    CUE = {"time": 1, "type": "note_on", "channel": 1, "note": 60, "velocity": 127, "lane": "Motor"}
    LAYER = {"name": "Motor", "protocol": "midi", "channel": 1}

    def update(self, contents, layers=()):
        """Save what an editor sent. Returns the leader and its file."""
        with tempfile.TemporaryDirectory() as folder, patch.object(leader.threading, "Thread", InlineThread), \
                patch.object(leader.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(contents).encode())):
            node = make_leader()
            node._send_schedule_response = MagicMock()
            node.schedule = SimpleNamespace(layers=list(layers), cues=[])
            node._schedule_write_path = lambda: Path(folder, "schedule.json")
            node._handle_schedule_update({"source_url": "http://192.168.1.2:8080/x"}, ANY_ADDRESS)
            return node, json.loads(Path(folder, "schedule.json").read_text())

    def test_layers_are_saved_with_the_cues(self):
        node, saved = self.update({"layers": [self.LAYER], "cues": [self.CUE]})
        self.assertEqual(node.schedule.layers, [self.LAYER])
        self.assertEqual(saved, {"layers": [self.LAYER], "cues": [self.CUE]})

    def test_an_editor_that_does_not_know_layers_leaves_them_alone(self):
        node, saved = self.update([self.CUE], layers=[self.LAYER])
        self.assertEqual(node.schedule.layers, [self.LAYER])
        self.assertEqual(saved["layers"], [self.LAYER])

    def test_without_layers_the_file_stays_a_plain_list(self):
        self.assertEqual(self.update([self.CUE])[1], [self.CUE])

    def try_cue(self, cue, **outputs):
        node = make_leader()
        for name, output in outputs.items():
            setattr(node, name, output)
        with patch.object(leader, "find_serial_port", lambda: outputs.get("port")):
            node._try_cue(cue)
        return node

    def test_trying_a_cue_says_why_it_was_not_sent(self):
        with self.assertRaisesRegex(leader.ScheduleError, "No MIDI box"):
            self.try_cue(self.CUE)
        with self.assertRaisesRegex(leader.ScheduleError, "notes only"):
            self.try_cue({"type": "control_change", "control": 1, "value": 2}, port="/dev/ttyACM0")
        unreachable = SimpleNamespace(send_cue=lambda cue: False)
        with self.assertRaisesRegex(leader.ScheduleError, "light box"):
            self.try_cue({"protocol": "dmx"}, dmx_output=unreachable)
        denied = SimpleNamespace(send_cue=lambda cue: False, last_error="Add this user to the dialout group.")
        with self.assertRaisesRegex(leader.ScheduleError, "dialout"):
            self.try_cue({"protocol": "dmx"}, dmx_output=denied)

    def test_a_midi_cue_can_be_tried(self):
        box = MagicMock()
        self.try_cue(self.CUE, port="/dev/ttyACM0", midi_manager=box)
        box.send_cue_message.assert_called_once_with(self.CUE)

    def try_bulbs(self, answer):
        node = make_leader()
        node.wiz_output = SimpleNamespace(try_cue=lambda cue: answer)
        return node._try_cue({"protocol": "wiz", "bulbs": []})

    def test_trying_a_bulbs_cue_says_how_many_answered(self):
        self.assertEqual(self.try_bulbs((["d8a01100d128"], [], False)), "The bulb answered.")
        self.assertEqual(self.try_bulbs((["a" * 12, "b" * 12], [], False)), "Both bulbs answered.")
        self.assertEqual(self.try_bulbs((["a" * 12] * 5, [], False)), "All 5 bulbs answered.")

    def test_trying_a_bulbs_cue_says_what_is_wrong(self):
        for answer, words in (
            (([], [], False), "No bulb answered. Check that the bulbs are switched on and on the same network as this screen."),
            ((["d8a01100d128"], [], True), "The bulbs refuse commands. In the WiZ app, open Settings, Security, and choose Allow all controls."),
            (([], ["d8a01100d128"], False), "Bulb D128 did not answer. Check that it is switched on."),
            ((["a" * 12], ["d8a01100d128", "d8a01100fc98"], False), "Bulbs D128 and FC98 did not answer. Check that they are switched on."),
            ((["a" * 12], ["d8a01100d128", "d8a01100fc98", "d8a011008a1b"], False), "Bulbs D128, FC98 and 8A1B did not answer. Check that they are switched on."),
        ):
            with self.subTest(answer), self.assertRaises(leader.ScheduleError) as caught:
                self.try_bulbs(answer)
            self.assertEqual(str(caught.exception), words)

    def test_the_page_gets_the_bulbs_message_and_the_list_of_layer_kinds(self):
        node = make_leader()
        node._try_cue = lambda cue: "The bulb answered."
        node._send_schedule_response = MagicMock()
        with patch.object(leader.threading, "Thread", InlineThread):
            node._handle_schedule_test({"cue": {"time": 1, "protocol": "wiz", "color": "#ff0000"}}, ANY_ADDRESS)
        node._send_schedule_response.assert_called_once_with("schedule_test_result", ANY_ADDRESS[0], status="ok", message="The bulb answered.")
        node = make_leader()
        node._send_unicast = MagicMock()
        node.schedule = SimpleNamespace(usb_schedule_path=None, layers=[])
        node._send_schedule_response("schedule_state", "10.0.0.2", status="ok")
        self.assertEqual(node._send_unicast.call_args[0][0]["protocols"], ["osc", "midi", "dmx", "wiz"])

    def test_finding_and_blinking_bulbs_are_answered_to_the_asker(self):
        node = make_leader()
        node._recent_requests = leader.deque(maxlen=32)
        node._send_unicast = MagicMock()
        node.wiz_output = SimpleNamespace(find=lambda: [{"mac": "d8a01100d128"}], blink=lambda mac: mac == "d8a01100d128")
        with patch.object(leader.threading, "Thread", InlineThread):
            node._handle_find_bulbs({"request_id": "a"}, ANY_ADDRESS)
            node._handle_find_bulbs({"request_id": "a"}, ANY_ADDRESS)  # the broadcast copy
            node._handle_find_bulbs({"request_id": "b", "target_device_id": "someone-else"}, ANY_ADDRESS)
            node._handle_blink_bulb({"request_id": "c", "mac": "D8:A0:11:00:D1:28"}, ANY_ADDRESS)
            node._handle_blink_bulb({"request_id": "d", "mac": "d8a01100fc98"}, ANY_ADDRESS)
        answers = [call[0][0] for call in node._send_unicast.call_args_list]
        self.assertEqual([answer["type"] for answer in answers], ["bulbs_found", "bulb_blinked", "bulb_blinked"])
        self.assertEqual(answers[0]["bulbs"], [{"mac": "d8a01100d128"}])
        self.assertEqual(answers[1]["status"], "ok")
        self.assertEqual((answers[2]["status"], answers[2]["message"]), ("error", "Bulb FC98 did not answer. Check that it is switched on."))


class TestRepeatedRequests(unittest.TestCase):
    """The controller sends every command directly and by broadcast, so each
    one arrives twice. "Try it now" must still move a motor once."""

    CUE = {"time": 1, "protocol": "osc", "host": "10.0.0.5", "port": 9000, "address": "/motor", "args": [1]}

    def make(self):
        node = make_leader()
        node._recent_requests = leader.deque(maxlen=32)
        node.osc_handler = SimpleNamespace(send_cue=MagicMock(return_value=True))
        node._send_schedule_response = MagicMock()
        threads = patch.object(leader.threading, "Thread", InlineThread)
        threads.start()
        self.addCleanup(threads.stop)
        return node

    def test_one_request_fires_once(self):
        node = self.make()
        message = {"cue": self.CUE, "request_id": "a"}
        node._handle_schedule_test(dict(message), ANY_ADDRESS)
        node._handle_schedule_test(dict(message), ANY_ADDRESS)
        node.osc_handler.send_cue.assert_called_once()
        node._handle_schedule_test({"cue": self.CUE, "request_id": "b"}, ANY_ADDRESS)
        self.assertEqual(node.osc_handler.send_cue.call_count, 2)

    def test_an_older_controller_without_request_ids_still_works(self):
        node = self.make()
        node._handle_schedule_test({"cue": self.CUE}, ANY_ADDRESS)
        node._handle_schedule_test({"cue": self.CUE}, ANY_ADDRESS)
        self.assertEqual(node.osc_handler.send_cue.call_count, 2)

    def test_one_save_is_fetched_once(self):
        node = self.make()
        message = {"source_url": "http://192.168.1.2:8080/x", "request_id": "a"}
        with patch.object(leader.threading, "Thread") as thread:
            node._handle_schedule_update(dict(message), ANY_ADDRESS)
            node._handle_schedule_update(dict(message), ANY_ADDRESS)
        thread.assert_called_once()


class TestSavedSettings(unittest.TestCase):
    def save(self, before, after, updates):
        node = make_leader()
        node.command_manager = SimpleNamespace(send_command=MagicMock())
        node.config = SimpleNamespace(
            device_id="long-wall", display_mode="mirror", display_films={}, display_loop="together",
            get_editable_values=MagicMock(side_effect=[before, after]),
            clean_and_save_config=MagicMock(),
        )
        with patch.object(leader.os, "execv") as execv, patch.object(leader.time, "sleep"):
            node._handle_config_update({"updates": updates}, ANY_ADDRESS)
        result = node.command_manager.send_command.call_args[0][0]
        self.assertFalse(result["requires_restart"])
        return execv.called

    def test_a_changed_setting_restarts_ksync_by_itself(self):
        self.assertTrue(self.save({"crop_mode": "letterbox"}, {"crop_mode": "crop-to-fill"},
                                  {"crop_mode": "crop-to-fill"}))

    def test_saving_without_a_change_does_not_interrupt_the_show(self):
        self.assertFalse(self.save({"crop_mode": "letterbox"}, {"crop_mode": "letterbox"},
                                   {"crop_mode": "letterbox"}))


class TestCueOutputs(unittest.TestCase):
    MIDI_CUE = {"time": 1, "note": 60, "velocity": 127}
    OSC_CUE = {"time": 1, "protocol": "osc", "address": "/lights", "args": []}

    def test_cue_outputs_have_no_switches(self):
        fields = {field["key"] for field in EDITABLE_CONFIG_FIELDS["leader"]}
        for key in ("enable_midi", "enable_osc"):
            self.assertNotIn(key, fields)
            self.assertNotIn(key, CONFIG_ROLE_KEYS["leader"])

    def prepare(self, cues, port):
        node = make_leader()
        node.midi_manager = node.midi_scheduler = None
        with patch.object(leader, "find_serial_port", lambda: port), \
                patch.object(leader, "MidiManager") as manager, patch.object(leader, "MidiScheduler"):
            node._prepare_midi(cues)
        return manager.called

    def test_midi_needs_both_a_cue_and_a_plugged_in_box(self):
        self.assertTrue(self.prepare([self.MIDI_CUE], "/dev/ttyACM0"))
        self.assertFalse(self.prepare([self.MIDI_CUE], None))
        # Never write to some unrelated USB device the show does not use.
        self.assertFalse(self.prepare([self.OSC_CUE], "/dev/ttyACM0"))
        self.assertFalse(self.prepare([], "/dev/ttyACM0"))

    def test_cue_outputs_reports_plugged_in_usb_dmx_device(self):
        node = make_leader()
        node.schedule = SimpleNamespace(get_cues=lambda: [{"time": 1, "protocol": "dmx", "channel": 1, "values": [255]}])
        with patch.object(leader, "find_serial_port", lambda: ""), \
                patch.object(leader, "find_usb_dmx_port", lambda: "/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0"):
            outputs = node._cue_outputs()
        self.assertEqual(outputs["dmx"], {"device": "/dev/serial/by-id/usb-ENTTEC_DMX_USB_PRO_EN243943-if00-port0", "cues": 1})


if __name__ == "__main__":
    unittest.main()
