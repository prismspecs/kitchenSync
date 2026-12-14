#!/usr/bin/env python3

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from remote import controller
from remote.controller import compute_latency_compensation, resolve_byte_range


class TestRemoteController(unittest.TestCase):
    def test_resolve_byte_range_accepts_common_browser_requests(self):
        self.assertIsNone(resolve_byte_range(None, 1000))
        self.assertEqual(resolve_byte_range("bytes=100-199", 1000), (100, 199))
        self.assertEqual(resolve_byte_range("bytes=100-", 1000), (100, 999))
        self.assertEqual(resolve_byte_range("bytes=-200", 1000), (800, 999))

    def test_resolve_byte_range_clamps_suffix_to_file_size(self):
        self.assertEqual(resolve_byte_range("bytes=-1500", 1000), (0, 999))

    def test_resolve_byte_range_rejects_invalid_ranges(self):
        invalid_ranges = [
            "items=0-1",
            "bytes=500-100",
            "bytes=1000-1001",
            "bytes=-0",
        ]

        for range_header in invalid_ranges:
            with self.subTest(range_header=range_header):
                with self.assertRaises(ValueError):
                    resolve_byte_range(range_header, 1000)

    def test_compute_latency_compensation_respects_toggle(self):
        self.assertEqual(compute_latency_compensation(0.040, True, 0.5), 0.020)
        self.assertEqual(compute_latency_compensation(0.040, False, 0.5), 0.0)
        self.assertEqual(compute_latency_compensation(0.0, True, 0.5), 0.0)

    def test_find_media_path_uses_exact_local_filenames(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            clip = Path(tmpdir) / "clip.mp4"
            clip.write_bytes(b"not really a video")

            fake_video_manager = SimpleNamespace(
                list_videos=lambda: [{"name": "clip.mp4", "path": str(clip)}]
            )
            with patch.object(controller, "video_manager", fake_video_manager):
                self.assertEqual(controller._find_media_path("clip.mp4"), clip)
                self.assertIsNone(controller._find_media_path("../clip.mp4"))
                self.assertIsNone(controller._find_media_path("missing.mp4"))

    def test_static_files_never_come_from_outside_the_static_folder(self):
        """GET /static/../../controller.py once returned the source, and the
        same trick reached config files with WiFi passwords."""
        self.assertIsNotNone(controller._find_static_path("/static/js/app.js"))
        for path in (
            "/static/../../controller.py",
            "/static/..%2f..%2fcontroller.py",
            "/static/%2e%2e/index.html",
            "/static//etc/passwd",
            "/static/",
            "/static/js/missing.js",
            "/static/\0",
        ):
            with self.subTest(path=path):
                self.assertIsNone(controller._find_static_path(path))

    def test_filenames_from_the_network_cannot_leave_the_media_folder(self):
        for name in ("../ksync.ini", "/etc/passwd", "a/b.mp4", "..", "", None, "a\\b.mp4", "a\0.mp4"):
            with self.subTest(name=name):
                self.assertFalse(controller.is_film_name(name))
        # Plain names, but not films. kSync's own folder is searched too.
        for name in ("ksync_webui.ini", "leader.py", ".mp4", "schedule.json", "film.mp4.ini"):
            with self.subTest(name=name):
                self.assertFalse(controller.is_film_name(name))
        for name in ("My film (final).mp4", "LOOP.MOV", "x_pi5.hevc"):
            with self.subTest(name=name):
                self.assertTrue(controller.is_film_name(name))

        with tempfile.TemporaryDirectory() as tmpdir:
            media = Path(tmpdir) / "media"
            media.mkdir()
            outside = Path(tmpdir) / "ksync.ini"
            outside.write_text("keep me")
            manager = controller.VideoFileManager()
            manager.fallback_sources = [str(media)]
            with patch.object(manager, "_get_usb_mount_points", lambda: []):
                self.assertFalse(manager.delete_video("../ksync.ini"))
                (media / "ksync.ini").write_text("keep me too")
                self.assertFalse(manager.delete_video("ksync.ini"))
            self.assertTrue(outside.exists())
            self.assertTrue((media / "ksync.ini").exists())

    def test_the_controller_leaves_other_drives_alone(self):
        """It runs on someone's own computer. Films on a backup drive that
        happens to be plugged in are not part of the show."""
        with tempfile.TemporaryDirectory() as tmpdir:
            drive, stick = Path(tmpdir) / "drive", Path(tmpdir) / "stick"
            for folder in (drive, stick):
                folder.mkdir()
                (folder / f"{folder.name}.mp4").write_bytes(b"film")
            mounts = f"/dev/sdb1 on {drive} type ext4\n/dev/sdc1 on {stick} type vfat\n"
            mounted = patch(
                "video.file_manager.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout=mounts.replace(tmpdir, f"/media/..{tmpdir}")),
            )
            with mounted:
                anywhere = controller.VideoFileManager()
                careful = controller.VideoFileManager(scan_usb_drives=False)
                with_stick = controller.VideoFileManager(usb_mount_point=str(stick), scan_usb_drives=False)
                self.assertIsNotNone(anywhere.find_video_file("drive.mp4"))
                self.assertIsNone(careful.find_video_file("drive.mp4"))
                self.assertFalse(careful.delete_video("drive.mp4"))
                self.assertTrue((drive / "drive.mp4").exists())
                self.assertIsNone(with_stick.find_video_file("drive.mp4"))
                self.assertIsNotNone(with_stick.find_video_file("stick.mp4"))
        self.assertFalse(controller.video_manager.scan_usb_drives)

    def test_only_films_can_be_downloaded(self):
        """GET /api/media/download?filename=ksync_webui.ini returned the
        controller's config, WiFi passwords included."""
        with tempfile.TemporaryDirectory() as tmpdir:
            secret = Path(tmpdir) / "ksync_webui.ini"
            secret.write_text("wifi_password = hunter22")
            manager = SimpleNamespace(list_videos=lambda: [], find_video_file=lambda name: str(secret))
            with patch.object(controller, "video_manager", manager):
                self.assertIsNone(controller._find_media_path("ksync_webui.ini"))

    def test_wifi_passwords_never_reach_the_browser(self):
        snapshot = {"role": "leader", "values": {
            "wifi_ssid": "Venue", "wifi_password": "hunter22", "hotspot_password": "",
        }}
        public = controller.without_secrets(snapshot)
        self.assertEqual(public["values"]["wifi_password"], controller.SECRET_MASK)
        self.assertEqual(public["values"]["hotspot_password"], "")
        self.assertEqual(public["values"]["wifi_ssid"], "Venue")
        # The stored copy keeps the real one.
        self.assertEqual(snapshot["values"]["wifi_password"], "hunter22")

    def test_no_device_password_is_in_the_page_state(self):
        reported = {
            "role": "collaborator", "updated_at": controller.time.time(),
            "values": {"wifi_password": "hunter22", "hotspot_password": "hunter23"},
        }
        with patch.dict(controller.config_snapshots, {"long-wall": reported}), \
                patch.dict(controller.config_messages, {"no-config-yet": {"updated_at": controller.time.time()}}):
            state = controller.build_ui_state()
        devices = {device["device_id"]: device for device in state["devices"]}
        self.assertEqual(devices["long-wall"]["config"]["values"]["wifi_password"], controller.SECRET_MASK)
        self.assertIsNone(devices["no-config-yet"]["config"])
        self.assertNotIn("hunter2", json.dumps(state))

    def test_saving_an_untouched_password_field_keeps_the_password(self):
        sent = []
        handler = controller.RemoteHandler.__new__(controller.RemoteHandler)
        handler.path = "/api/config/save"
        handler._send_json = MagicMock()
        handler._read_json_body = lambda: {"device_id": "long-wall", "updates": {
            "wifi_password": controller.SECRET_MASK, "hotspot_password": "new-password", "wifi_ssid": "Venue",
        }}
        with patch.object(controller.command_manager, "send_command", lambda msg, **_: sent.append(msg)):
            handler._post()
        self.assertEqual(sent[0]["updates"], {"hotspot_password": "new-password", "wifi_ssid": "Venue"})

    def test_thumbnail_sizes_are_cached_apart_and_limited_to_known_names(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            clip = Path(tmpdir) / "clip.mp4"
            clip.write_bytes(b"not really a video")

            def fake_generate(source, target, size="card"):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(size.encode())
                return True

            with patch.object(controller, "THUMBNAIL_DIR", Path(tmpdir) / "thumbs"), \
                    patch.object(controller, "_find_media_path", lambda name: clip), \
                    patch.object(controller, "_generate_thumbnail", side_effect=fake_generate) as generate:
                card = controller.get_thumbnail_path("clip.mp4")
                wall = controller.get_thumbnail_path("clip.mp4", "wall")
                self.assertEqual(card.read_bytes(), b"card")
                self.assertEqual(wall.read_bytes(), b"wall")

                controller.get_thumbnail_path("clip.mp4", "wall")
                self.assertEqual(generate.call_count, 2)

                self.assertIsNone(controller.get_thumbnail_path("clip.mp4", "../../etc"))
                self.assertEqual(generate.call_count, 2)

    def test_find_media_path_serves_new_file_before_inventory_scan(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            clip = Path(tmpdir) / "converted_pi5_hevc.mp4"
            clip.write_bytes(b"newly converted video")

            fake_video_manager = SimpleNamespace(
                list_videos=lambda: [],
                find_video_file=lambda filename: str(clip) if filename == clip.name else None,
            )
            with patch.object(controller, "video_manager", fake_video_manager):
                self.assertEqual(controller._find_media_path(clip.name), clip)
                self.assertIsNone(controller._find_media_path("../converted_pi5_hevc.mp4"))

    def test_conversion_job_payload_only_exposes_active_jobs(self):
        active = controller.ConversionJob(
            device_id="pi-1",
            status="converting",
            convert_progress=42.5,
            output_filename="clip_pi5_hevc.mp4",
            source_filename="clip.mov",
            target_codec="hevc",
        )
        with patch.object(controller, "_get_conversion_job", return_value=active):
            self.assertEqual(
                controller._conversion_job_payload("pi-1"),
                {
                    "status": "converting",
                    "convert_progress": 42.5,
                    "upload_progress": 0.0,
                    "output_filename": "clip_pi5_hevc.mp4",
                    "source_filename": "clip.mov",
                    "target_codec": "hevc",
                },
            )

        active.status = "complete"
        with patch.object(controller, "_get_conversion_job", return_value=active):
            self.assertIsNone(controller._conversion_job_payload("pi-1"))

    def test_the_page_version_moves_with_its_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(controller, "TEMPLATE_DIR", Path(folder)):
            script = Path(folder, "static", "js", "app.js")
            script.parent.mkdir(parents=True)
            script.write_text("old")
            before = controller.page_version()
            self.assertEqual(controller.page_version(), before)
            os.utime(script, (1, 1))
            self.assertNotEqual(controller.page_version(), before)

    def test_every_script_and_stylesheet_carries_the_page_version(self):
        for page in controller.TEMPLATE_DIR.glob("*.html"):
            links = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.read_text(encoding="utf-8"))
            self.assertTrue(links, page.name)
            for link in links:
                self.assertTrue(link.endswith("?v={{version}}"), f"{page.name}: {link}")

    def test_build_ui_state_includes_latency_metrics(self):
        fake_command_manager = type(
            "FakeCommandManager",
            (),
            {
                "get_collaborators": lambda self: {
                    "collab-1": {
                        "ip": "10.0.0.2",
                        "status": "ready",
                        "online": True,
                        "video_file": "clip.mp4",
                        "hard_seeks": 3,
                    }
                },
                "get_average_rtt": lambda self: 0.040,
                "get_device_average_rtt": lambda self, device_id: 0.025 if device_id == "collab-1" else 0.0,
            },
        )()

        with patch.object(controller, "command_manager", fake_command_manager), patch.object(
            controller,
            "config",
            type(
                "FakeConfig",
                (),
                {
                    "enable_latency_compensation": True,
                    "latency_factor": 0.5,
                    "emulated_render_lag": 0.05,
                    "role_name": lambda *args: "leader",
                    "video_driver": "gstreamer",
                },
            )(),
        ), patch.object(controller, "refresh_local_snapshot", lambda: None), patch.object(
            controller,
            "list_available_videos",
            lambda: ["clip.mp4"],
        ), patch.object(controller, "list_available_schedules", lambda: []):
            state = controller.build_ui_state()

        self.assertEqual(state["latency"]["avg_rtt_ms"], 40.0)
        self.assertEqual(state["latency"]["compensation_ms"], 20.0)
        collaborator = next(device for device in state["devices"] if device["device_id"] == "collab-1")
        self.assertEqual(collaborator["latency_ms"], 25.0)
        self.assertEqual(collaborator["hard_seeks"], 3)

    def test_build_ui_state_labels_discovered_leader_without_snapshot(self):
        fake_command_manager = type(
            "FakeCommandManager",
            (),
            {
                "get_collaborators": lambda self: {
                    "leader-1": {
                        "ip": "10.0.0.1",
                        "status": "leader",
                        "online": True,
                        "video_file": "clip.mp4",
                        "last_seen": 1234.0,
                        "displays": {"mode": "mirror", "films": {}, "list": []},
                    }
                },
                "get_average_rtt": lambda self: 0.0,
                "get_device_average_rtt": lambda self, device_id: 0.0,
            },
        )()

        with patch.object(controller, "command_manager", fake_command_manager), patch.object(
            controller,
            "config",
            type(
                "FakeConfig",
                (),
                {
                    "enable_latency_compensation": False,
                    "latency_factor": 0.5,
                    "emulated_render_lag": 0.05,
                    "role_name": lambda *args: "leader",
                    "video_driver": "gstreamer",
                },
            )(),
        ), patch.object(controller, "refresh_local_snapshot", lambda: None), patch.object(
            controller, "config_snapshots", {}
        ), patch.object(controller, "config_messages", {}), patch.object(
            controller,
            "list_available_videos",
            lambda: ["clip.mp4"],
        ), patch.object(controller, "list_available_schedules", lambda: []):
            state = controller.build_ui_state()

        leader = next(device for device in state["devices"] if device["device_id"] == "leader-1")
        self.assertEqual(leader["role"], "leader")
        self.assertEqual(leader["last_seen"], 1234.0)
        self.assertEqual(leader["displays"]["mode"], "mirror")

    def test_the_reported_position_counts_on_until_the_next_report(self):
        info = {"is_playing": True, "position": 30.0, "duration": 33.0, "position_at": 100.0}
        with patch.object(controller.time, "time", lambda: 102.0):
            self.assertEqual(controller.film_position(info), 32.0)
        with patch.object(controller.time, "time", lambda: 105.0):
            self.assertEqual(controller.film_position(info), 2.0)

    def test_no_position_when_stopped_silent_or_from_an_older_version(self):
        now = {"is_playing": True, "position": 1.0, "duration": 33.0, "position_at": 100.0}
        with patch.object(controller.time, "time", lambda: 101.0):
            self.assertIsNone(controller.film_position({**now, "is_playing": False}))
            self.assertIsNone(controller.film_position({"is_playing": True}))
            self.assertIsNone(controller.film_position({}))
        with patch.object(controller.time, "time", lambda: 160.0):
            self.assertIsNone(controller.film_position(now))

    def test_start_remote_starts_listener_before_latency_probing(self):
        call_order = []

        class FakeCommandManager:
            def register_handler(self, *_args, **_kwargs):
                return None

            def start_listening(self):
                call_order.append("start_listening")

            def start_latency_probing(self):
                call_order.append("start_latency_probing")

        class FakeThread:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                return None

        fake_server = MagicMock()

        with patch.object(controller, "update_runtime_from_config", lambda: None), patch.object(
            controller,
            "command_manager",
            FakeCommandManager(),
        ), patch.object(controller.sync_broadcaster, "setup_socket", lambda: None), patch.object(
            controller.threading,
            "Thread",
            FakeThread,
        ), patch.object(controller, "RobustRemoteServer", MagicMock(return_value=fake_server)), patch.object(
            controller,
            "log_info",
            lambda *args, **kwargs: None,
        ):
            controller.start_remote()

        self.assertEqual(call_order, ["start_listening", "start_latency_probing"])


if __name__ == "__main__":
    unittest.main()