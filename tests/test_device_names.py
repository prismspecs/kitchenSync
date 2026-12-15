#!/usr/bin/env python3
"""Screen names: the ks- convention, the default name, and renames."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from config import manager
from config.manager import ConfigManager, is_device_name
from networking.communication import CommandManager
from remote import controller


class Files:
    """Temp dir with fake /proc and /etc files, patched into the manager."""

    def __init__(self, test, cpuinfo=None, model=None, machine_id=None, node=0x00e04ca0dd99):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        paths = {}
        for attr, name, text in (("CPUINFO_PATH", "cpuinfo", cpuinfo),
                                 ("DEVICE_TREE_MODEL_PATH", "model", model),
                                 ("MACHINE_ID_PATH", "machine-id", machine_id)):
            p = d / name
            if text is not None:
                p.write_text(text)
            paths[attr] = str(p)
        for attr, value in paths.items():
            patcher = patch.object(manager, attr, value)
            patcher.start()
            test.addCleanup(patcher.stop)
        patcher = patch.object(manager.uuid, "getnode", return_value=node)
        patcher.start()
        test.addCleanup(patcher.stop)
        patcher = patch.object(manager.USBConfigLoader, "find_config_on_usb", return_value=None)
        patcher.start()
        test.addCleanup(patcher.stop)
        patcher = patch.object(manager.USBConfigLoader, "find_video_on_usb", return_value=None)
        patcher.start()
        test.addCleanup(patcher.stop)

    def ini(self, name, text):
        p = Path(self.dir.name) / "ksync.ini"
        if name is not None:
            p.write_text(f"[KITCHENSYNC]\nrole = collaborator\ndevice_id = {name}\n")
        return str(p)


PI_CPUINFO = "processor : 0\nSerial\t\t: 10000000a1b2C3D4\nModel : Raspberry Pi 5\n"


class TestIsDeviceName(unittest.TestCase):
    def test_accepts(self):
        for name in ("ks-pc-dd99", "ks-lobby", "ks-stage-left-2", "ks-" + "a" * 21):
            self.assertTrue(is_device_name(name), name)
        self.assertEqual(len("ks-" + "a" * 21), 24)

    def test_rejects(self):
        for name in ("pi-a0dd99", "pi5_1", "ks-", "ks--a", "ks-a-", "KS-lobby",
                     "ks-Lobby", "ks-a_b", "ks-" + "a" * 22, None, 5):
            self.assertFalse(is_device_name(name), repr(name))


class TestDefaultName(unittest.TestCase):
    def test_pi(self):
        Files(self, cpuinfo=PI_CPUINFO)
        self.assertEqual(ConfigManager().default_device_id(), "ks-pi-c3d4")

    def test_pi_detected_by_device_tree_without_serial(self):
        Files(self, cpuinfo="Serial : 0000000000000000\n", model="Raspberry Pi 4 Model B")
        self.assertEqual(ConfigManager().default_device_id(), "ks-pi-dd99")

    def test_pc(self):
        Files(self, cpuinfo="processor : 0\n")
        self.assertEqual(ConfigManager().default_device_id(), "ks-pc-dd99")

    def test_random_mac_falls_back_to_machine_id(self):
        Files(self, cpuinfo="", machine_id="0123456789abcdef0123456789abBEEF\n", node=0x010000000001)
        self.assertEqual(ConfigManager().default_device_id(), "ks-pc-beef")

    def test_random_mac_without_machine_id_is_random_but_stable(self):
        Files(self, cpuinfo="", node=0x010000000001)
        cm = ConfigManager()
        first = cm.default_device_id()
        self.assertTrue(is_device_name(first))
        self.assertEqual(first, cm.default_device_id())


class TestSettling(unittest.TestCase):
    def load(self, name, **kw):
        files = Files(self, **kw)
        path = files.ini(name, None)
        before = Path(path).read_text() if name is not None else None
        cm = ConfigManager(path)
        if before is not None:
            self.assertEqual(Path(path).read_text(), before, "loading must not write the file")
        return cm, path

    def test_legacy_pc_name(self):
        cm, _ = self.load("pi-a0dd99", cpuinfo="")
        self.assertEqual(cm.device_id, "ks-pc-dd99")
        self.assertEqual(cm.get("device_id"), "ks-pc-dd99")
        self.assertEqual(cm.get_editable_values("collaborator")["device_id"], "ks-pc-dd99")

    def test_legacy_pi_name(self):
        cm, _ = self.load("pi5_1", cpuinfo=PI_CPUINFO)
        self.assertEqual(cm.device_id, "ks-pi-c3d4")
        self.assertEqual(cm.get("device_id"), "ks-pi-c3d4")

    def test_valid_name_kept(self):
        cm, _ = self.load("ks-lobby", cpuinfo="")
        self.assertEqual(cm.device_id, "ks-lobby")

    def test_missing_name_gets_default(self):
        files = Files(self, cpuinfo="")
        p = Path(files.dir.name) / "ksync.ini"
        p.write_text("[KITCHENSYNC]\nrole = collaborator\n")
        cm = ConfigManager(str(p))
        self.assertEqual(cm.get("device_id"), "ks-pc-dd99")
        self.assertNotIn("device_id", p.read_text())

    def test_default_config_branch_is_named(self):
        Files(self, cpuinfo="")
        cm = ConfigManager(None)
        self.assertEqual(cm.get("device_id"), "ks-pc-dd99")

    def test_usb_config_is_settled_not_written(self):
        files = Files(self, cpuinfo="")
        usb = Path(files.dir.name) / "usb.ini"
        usb.write_text("[KITCHENSYNC]\nrole = collaborator\ndevice_id = pi-001\n")
        with patch.object(manager.USBConfigLoader, "find_config_on_usb", return_value=str(usb)):
            cm = ConfigManager()
        self.assertEqual(cm.device_id, "ks-pc-dd99")
        self.assertIn("pi-001", usb.read_text())

    def test_save_ignores_invalid_name_and_accepts_valid(self):
        cm, path = self.load("ks-lobby", cpuinfo="")
        target = str(Path(path).with_name("out.ini"))
        cm.clean_and_save_config(target, {"device_id": "Bad Name"}, role="collaborator")
        self.assertIn("device_id = ks-lobby", Path(target).read_text())
        cm.clean_and_save_config(target, {"device_id": "ks-stage"}, role="collaborator")
        self.assertIn("device_id = ks-stage", Path(target).read_text())

    def test_save_writes_settled_name_when_not_updated(self):
        cm, path = self.load("pi-001", cpuinfo="")
        target = str(Path(path).with_name("out.ini"))
        cm.clean_and_save_config(target, {"overlay": True}, role="collaborator")
        self.assertIn("device_id = ks-pc-dd99", Path(target).read_text())

    def test_reset_defaults_keep_the_name(self):
        cm, path = self.load("ks-lobby", cpuinfo="")
        for role in ("leader", "collaborator", "bystander"):
            self.assertIsNone(cm.get_default_values(role)["device_id"])
        target = str(Path(path).with_name("out.ini"))
        cm.clean_and_save_config(target, cm.get_default_values("collaborator"), role="collaborator")
        self.assertIn("device_id = ks-lobby", Path(target).read_text())

    def test_kitchensync_persists_settled_name(self):
        try:
            import kitchensync
        except Exception as exc:  # heavy imports unavailable
            self.skipTest(f"kitchensync not importable: {exc}")
        cm, path = self.load("pi-a0dd99", cpuinfo="")
        auto = kitchensync.kSyncAutoStart()
        auto.config = cm
        captured = {}
        with patch.object(cm, "update_local_config", side_effect=lambda f, u: captured.update(u)):
            auto._update_local_configs()
        self.assertEqual(captured["device_id"], "ks-pc-dd99")


class TestCommunicationRename(unittest.TestCase):
    def handler(self):
        cm = CommandManager.__new__(CommandManager)
        CommandManager.__init__(cm, broadcast_ip="127.0.0.1")
        import time
        cm.collaborators["ks-old"] = {"ip": "10.0.0.5", "last_seen": time.time()}
        return cm

    def test_rename_recorded_only_after_silence(self):
        for ago, expected in ((0.5, False), (2.0, False), (3.5, True)):
            cm = self.handler()
            cm.collaborators["ks-old"]["last_seen"] -= ago
            cm._handle_default_message({"type": "heartbeat", "device_id": "ks-new"}, ("10.0.0.5", 5006))
            self.assertNotIn("ks-old", cm.collaborators)
            self.assertEqual("ks-old" in cm.renamed, expected, ago)
            if expected:
                self.assertEqual(cm.renamed["ks-old"][0], "ks-new")


class TestControllerRenames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for target, value in (
            (controller, {"SCHEDULE_DRAFT_DIR": Path(self.tmp.name)}),
        ):
            for k, v in value.items():
                p = patch.object(target, k, v); p.start(); self.addCleanup(p.stop)
        for d in (controller.config_snapshots, controller.config_messages, controller.media_snapshots,
                  controller.requested_renames, controller.recent_renames,
                  controller.command_manager.collaborators, controller.command_manager.renamed):
            d.clear()
            self.addCleanup(d.clear)

    def post(self, body):
        handler = controller.RemoteHandler.__new__(controller.RemoteHandler)
        handler.path = "/api/config/save"
        handler._send_json = MagicMock()
        handler._read_json_body = lambda: body
        sent = []
        with patch.object(controller.command_manager, "send_command", lambda msg, **_: sent.append(msg)):
            handler._post()
        return handler._send_json.call_args, sent

    def test_bad_name_rejected(self):
        call, sent = self.post({"device_id": "ks-a", "updates": {"device_id": "pi-001"}})
        self.assertEqual(call.kwargs["status"], 400)
        self.assertEqual(call.args[0]["error"], controller.BAD_NAME_MESSAGE)
        self.assertEqual(sent, [])

    def test_taken_name_rejected(self):
        controller.config_snapshots["ks-b"] = {"role": "collaborator", "updated_at": 1}
        controller.command_manager.collaborators["ks-c"] = {"ip": "1.2.3.4", "last_seen": 1}
        for taken in ("ks-b", "ks-c"):
            call, sent = self.post({"device_id": "ks-a", "updates": {"device_id": taken}})
            self.assertEqual(call.kwargs["status"], 400)
            self.assertEqual(call.args[0]["error"], f"Another screen is already called {taken}.")
            self.assertEqual(sent, [])

    def test_good_name_accepted_and_recorded(self):
        call, sent = self.post({"device_id": "ks-a", "updates": {"device_id": "ks-lobby"}})
        self.assertEqual(call.kwargs["status"], 202)
        self.assertEqual(sent[0]["updates"], {"device_id": "ks-lobby"})
        self.assertEqual(controller.requested_renames["ks-a"][0], "ks-lobby")

    def test_same_name_is_not_a_rename(self):
        call, _ = self.post({"device_id": "ks-a", "updates": {"device_id": "ks-a"}})
        self.assertEqual(call.kwargs["status"], 202)
        self.assertNotIn("ks-a", controller.requested_renames)

    def test_requested_rename_moves_draft_and_drops_ghost(self):
        controller.config_snapshots["pi-a0dd99"] = {"role": "collaborator", "updated_at": controller.time.time()}
        controller.config_messages["pi-a0dd99"] = {"updated_at": controller.time.time()}
        controller.media_snapshots["pi-a0dd99"] = []
        controller.command_manager.collaborators["pi-a0dd99"] = {"ip": "1.1.1.1", "last_seen": 1}
        (Path(self.tmp.name) / "pi-a0dd99.json").write_text('{"cues": []}')
        controller.request_rename("pi-a0dd99", "ks-pc-dd99")
        controller.command_manager.collaborators["ks-pc-dd99"] = {"ip": "1.1.1.1", "last_seen": controller.time.time(),
                                                                  "status": "ready"}
        state = controller.build_ui_state()
        ids = [d["device_id"] for d in state["devices"]]
        self.assertNotIn("pi-a0dd99", ids)
        self.assertIn("ks-pc-dd99", ids)
        self.assertEqual(state["renamed"], {"pi-a0dd99": "ks-pc-dd99"})
        self.assertFalse((Path(self.tmp.name) / "pi-a0dd99.json").exists())
        self.assertEqual(json.loads((Path(self.tmp.name) / "ks-pc-dd99.json").read_text()), {"cues": []})

    def test_draft_never_overwritten(self):
        (Path(self.tmp.name) / "ks-a.json").write_text("old")
        (Path(self.tmp.name) / "ks-b.json").write_text("new")
        controller.command_manager.collaborators["ks-b"] = {"ip": "1.1.1.1", "last_seen": 1}
        controller.command_manager.renamed["ks-a"] = ("ks-b", controller.time.time())
        controller.settle_renames()
        self.assertEqual((Path(self.tmp.name) / "ks-b.json").read_text(), "new")

    def test_chain(self):
        controller.command_manager.renamed["ks-a"] = ("ks-b", controller.time.time())
        controller.settle_renames()
        controller.command_manager.renamed["ks-b"] = ("ks-c", controller.time.time())
        controller.settle_renames()
        self.assertEqual({o: n for o, (n, _) in controller.recent_renames.items()},
                         {"ks-a": "ks-c", "ks-b": "ks-c"})

    def test_unseen_request_expires(self):
        controller.requested_renames["ks-a"] = ("ks-b", controller.time.time() - 601)
        controller.settle_renames()
        self.assertEqual(controller.requested_renames, {})


if __name__ == "__main__":
    unittest.main()
