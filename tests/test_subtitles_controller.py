#!/usr/bin/env python3
"""The controller side of subtitles: files on this computer, sending them, the
subtitle-only updates and the Whisper job (with a fake interpreter, never Whisper)."""

import http.client
import json
import stat
import threading
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from remote import controller


class MediaFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.videos = ["Film.mp4", "Other.mkv"]
        for name in self.videos:
            (self.dir / name).write_bytes(b"v")
        manager = SimpleNamespace(
            get_primary_video_dir=lambda: str(self.dir),
            list_videos=lambda: [{"name": n, "path": str(self.dir / n)} for n in self.videos],
        )
        patcher = patch.object(controller, "video_manager", manager)
        patcher.start()
        self.addCleanup(patcher.stop)


class TestSubtitleFiles(MediaFolder):
    def test_files_are_grouped_by_video_with_language_words(self):
        for name in ("Film.en.srt", "Film.de.srt", "Film.zh.srt", "Film.xx.srt", "Loose.srt", "Stray.fr.srt"):
            (self.dir / name).write_text("1\n")
        files = {item["name"]: item for item in controller.list_subtitle_files()}
        self.assertEqual(files["Film.de.srt"]["video"], "Film.mp4")
        self.assertEqual(files["Film.de.srt"]["language"], "German")
        self.assertEqual(files["Film.zh.srt"]["language"], "Chinese")
        self.assertEqual(files["Film.xx.srt"]["language"], "xx")
        self.assertEqual(files["Loose.srt"]["language"], "Loose.srt")
        self.assertEqual(files["Stray.fr.srt"]["video"], "")
        order = [item["video"] for item in controller.list_subtitle_files()]
        self.assertEqual(order, sorted(order, key=lambda video: video or "￿"))

    def test_srt_names_are_found_and_cannot_leave_the_folder(self):
        (self.dir / "Film.en.srt").write_text("1\n")
        self.assertEqual(controller._find_media_path("Film.en.srt"), self.dir / "Film.en.srt")
        for bad in ("../Film.en.srt", "a/Film.en.srt", ".hidden.srt", "missing.en.srt"):
            with self.subTest(name=bad):
                self.assertIsNone(controller._find_media_path(bad))

    def test_spoken_language_is_remembered_for_transcribe_again(self):
        (self.dir / "Film.en.srt").write_text("1\n")
        (self.dir / "Film.de.srt").write_text("1\n")
        controller.remember_spoken_language("Film.mp4", "en")
        spoken = {item["name"]: item["spoken"] for item in controller.list_subtitle_files()}
        self.assertEqual(spoken, {"Film.en.srt": True, "Film.de.srt": False})


class TestSubtitleUpdates(unittest.TestCase):
    def test_only_subtitle_keys_in_one_update(self):
        self.assertIsNone(controller.check_subtitle_update({"subtitles_on": True}))
        self.assertIsNone(controller.check_subtitle_update({"subtitle_file": "Film.de.srt", "subtitles_on": True}))
        self.assertIsNone(controller.check_subtitle_update({"subtitle_file": ""}))
        self.assertIsNone(controller.check_subtitle_update({"display_subtitles": json.dumps({"HDMI-1": "a.de.srt"})}))
        for bad in ({}, {"subtitles_on": True, "video_file": "x.mp4"}, {"subtitles_on": "yes"},
                    {"subtitle_file": "../x.srt"}, {"display_subtitles": "[]"},
                    {"display_subtitles": json.dumps({"HDMI-1": "x.mp4"})}):
            with self.subTest(bad=bad):
                self.assertIsNotNone(controller.check_subtitle_update(bad))

    def test_screens_without_subtitles_are_left_alone(self):
        sent = []
        snapshots = {"new": {"fields": [{"key": "subtitles_on"}]}, "old": {"fields": [{"key": "video_file"}]}}
        with patch.object(controller, "screens_online", lambda: ["new", "old"]), \
                patch.object(controller, "config_snapshots", snapshots):
            self.assertEqual(controller.screens_with_subtitles(), ["new"])
            with patch.object(controller.command_manager, "send_command", lambda msg, **kw: sent.append((msg, kw))):
                controller.send_subtitle_update("new", {"subtitles_on": True})
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0]["type"], "config_update")
        self.assertEqual(sent[0][0]["updates"], {"subtitles_on": True})


class TestTranscribeJob(MediaFolder):
    def fake_python(self, body):
        script = self.dir / "python-fake"
        script.write_text("#!/bin/sh\n" + textwrap.dedent(body))
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        patcher = patch.dict("os.environ", {"KSYNC_WHISPER_PYTHON": str(script)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def wait_done(self, video):
        for _ in range(100):
            if controller.transcribe_jobs_now()[video]["status"] != "running":
                return controller.transcribe_jobs_now()[video]
            time.sleep(0.05)
        self.fail("the job did not finish")

    def setUp(self):
        super().setUp()
        controller.transcribe_jobs.clear()
        self.addCleanup(controller.transcribe_jobs.clear)

    def test_missing_interpreter_says_how_to_install(self):
        with patch.dict("os.environ", {"KSYNC_WHISPER_PYTHON": str(self.dir / "nope")}):
            self.assertEqual(controller.start_transcription("Film.mp4"),
                             "Whisper is not installed on this computer. Run tools/setup_whisper.sh.")

    def test_a_job_reports_progress_then_sends_the_new_file(self):
        self.fake_python("""
            echo '{"progress": 0.5}'
            : > "$3/Film.en.srt"
            echo '{"done": "Film.en.srt", "language": "en"}'
        """)
        sent = []
        with patch.object(controller, "send_subtitles_to_screens", lambda names=None, device_ids=None: sent.append(names)):
            self.assertIsNone(controller.start_transcription("Film.mp4"))
            job = self.wait_done("Film.mp4")
        self.assertEqual(job["status"], "done")
        self.assertEqual(sent, [["Film.en.srt"]])
        self.assertEqual([f["spoken"] for f in controller.list_subtitle_files() if f["name"] == "Film.en.srt"], [True])

    def test_a_second_job_is_refused_while_one_runs(self):
        self.fake_python("""
            sleep 1
            echo '{"error": "No speech found."}'
        """)
        self.assertIsNone(controller.start_transcription("Film.mp4"))
        self.assertIn("Film.mp4 is being transcribed", controller.start_transcription("Other.mkv"))
        job = self.wait_done("Film.mp4")
        self.assertEqual((job["status"], job["error"]), ("error", "No speech found."))

    def test_a_job_that_dies_without_a_result_says_so(self):
        self.fake_python("exit 3\n")
        self.assertIsNone(controller.start_transcription("Film.mp4"))
        self.assertEqual(self.wait_done("Film.mp4")["error"], "The transcription stopped without a result. Try again.")

    def test_only_videos_of_this_computer_can_be_transcribed(self):
        self.assertEqual(controller.start_transcription("../x.mp4"), "That is not the name of a video.")
        self.assertEqual(controller.start_transcription("Gone.mp4"), "This computer does not have that video.")
        self.assertEqual(controller.start_transcription("Film.en.srt"), "That is not the name of a video.")


class TestSubtitleEndpoints(MediaFolder):
    """Over real HTTP from this computer, with the screens stood in for by a list."""

    def setUp(self):
        super().setUp()
        self.sent = []
        snapshots = {"wall": {"fields": [{"key": "subtitles_on"}]}, "old": {"fields": [{"key": "video_file"}]}}
        for target, name, value in (
            (controller, "config_snapshots", snapshots),
            (controller, "screens_online", lambda: ["wall", "old"]),
            (controller.command_manager, "send_command", lambda msg, **kw: self.sent.append((msg, kw))),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = controller.RobustRemoteServer(("127.0.0.1", 0), controller.RemoteHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None, raw=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Host": "localhost:8080", "Origin": "http://localhost:8080", **headers}
        connection.request(method, path, raw if raw is not None else json.dumps(body or {}), headers)
        response = connection.getresponse()
        response.data = response.read().decode(errors="replace")
        connection.close()
        return response

    def upload(self, name, data):
        boundary = "xBOUNDARYx"
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
        return self.ask("POST", "/api/media/upload", raw=body,
                        **{"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(body))})

    def test_an_uploaded_srt_is_kept_and_sent_to_the_screens(self):
        self.assertEqual(self.upload("Film.de.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHallo\n").status, 200)
        self.assertEqual((self.dir / "Film.de.srt").read_text().splitlines()[-1], "Hallo")
        notices = [msg for msg, _ in self.sent if msg["type"] == "file_upload_notify"]
        self.assertEqual({msg["filename"] for msg in notices}, {"Film.de.srt"})

    def test_a_bad_srt_upload_is_refused(self):
        self.assertEqual(self.upload("Film.de.srt", b"").status, 400)
        self.assertEqual(self.upload("notes.txt", b"x").status, 400)
        self.assertGreaterEqual(self.upload("../evil.srt", b"1\n").status, 400)
        self.assertFalse((self.dir.parent / "evil.srt").exists())
        self.assertEqual(self.upload("big.srt", b"x" * (controller.MAX_SUBTITLE_BYTES + 1)).status, 413)

    def test_a_setting_is_its_own_update_to_a_screen_that_knows_subtitles(self):
        response = self.ask("POST", "/api/subtitles/save",
                            {"device_id": "wall", "updates": {"subtitle_file": "Film.de.srt"}})
        self.assertEqual(response.status, 202)
        self.assertEqual([msg["updates"] for msg, _ in self.sent], [{"subtitle_file": "Film.de.srt"}])
        self.assertEqual(self.ask("POST", "/api/subtitles/save",
                                  {"device_id": "wall", "updates": {"subtitle_file": "a.srt", "video_file": "x.mp4"}}).status, 400)
        self.assertEqual(self.ask("POST", "/api/subtitles/save",
                                  {"device_id": "old", "updates": {"subtitles_on": True}}).status, 422)
        self.assertEqual(len(self.sent), 1)

    def test_all_screens_switch_together_but_only_those_that_can(self):
        self.assertEqual(self.ask("POST", "/api/subtitles/all", {"on": True}).status, 202)
        self.assertEqual([(kw.get("target_pi"), msg["updates"]) for msg, kw in self.sent], [("wall", {"subtitles_on": True})])
        self.assertEqual(self.ask("POST", "/api/subtitles/all", {"on": "maybe"}).status, 400)

    def test_a_save_of_ordinary_settings_never_carries_subtitle_keys(self):
        self.ask("POST", "/api/config/save",
                 {"device_id": "wall", "updates": {"subtitles_on": True, "sync_mode": "leader"}})
        for msg, _ in self.sent:
            if msg["type"] == "config_update":
                self.assertFalse(set(msg["updates"]) & controller.SUBTITLE_KEYS, msg)

    def test_transcribing_without_whisper_says_so(self):
        with patch.dict("os.environ", {"KSYNC_WHISPER_PYTHON": str(self.dir / "nope")}):
            response = self.ask("POST", "/api/subtitles/transcribe", {"filename": "Film.mp4"})
        self.assertEqual(response.status, 422)
        self.assertIn("Whisper is not installed on this computer. Run tools/setup_whisper.sh.", response.data)


if __name__ == "__main__":
    unittest.main()
