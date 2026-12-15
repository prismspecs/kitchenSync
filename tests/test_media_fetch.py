"""Copying a video from a screen to this computer, on the owner's button."""

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from networking import media_send  # noqa: E402
from remote import controller, login  # noqa: E402

GIB = 1024 ** 3
PASSWORD = "a long password"


class TestFetch(unittest.TestCase):
    OUTSIDE = "192.168.1.2:8080"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.media = Path(folder.name) / "media"
        self.media.mkdir()
        self.login = login.Login(Path(folder.name) / "login")
        self.login.set_password(PASSWORD)
        self.sent = []
        self.scans = []
        manager = SimpleNamespace(
            get_primary_video_dir=lambda: str(self.media),
            trigger_background_scan=lambda force=False: self.scans.append(force),
            list_videos=lambda: [],
            find_video_file=lambda name: None,
        )
        self.free = 10 * GIB
        for target, name, value in (
            (controller, "login", self.login),
            (controller, "video_manager", manager),
            (controller, "_own_address", lambda *_: "192.0.2.7"),
            (controller, "media_snapshots", {"wall": [{"name": "film.mp4", "size": 580_000_000}]}),
            (controller, "fetch_jobs", {}),
            (controller.shutil, "disk_usage", lambda _: SimpleNamespace(free=self.free)),
            (controller.command_manager, "send_command", lambda msg, **kw: self.sent.append((msg, kw))),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = controller.RobustRemoteServer(("127.0.0.1", 0), controller.RemoteHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        response = self.ask("POST", "/api/login", {"password": PASSWORD})
        self.cookie = response.getheader("Set-Cookie").split(";")[0]

    def ask(self, method, path, body=None, raw=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        data = raw if raw is not None else (json.dumps(body) if body is not None else None)
        connection.request(method, path, data, {"Host": self.OUTSIDE, **headers})
        response = connection.getresponse()
        response.text = response.read().decode(errors="replace")
        connection.close()
        return response

    def fetch(self, device_id="wall", filename="film.mp4"):
        return self.ask("POST", "/api/media/fetch", {"device_id": device_id, "filename": filename}, Cookie=self.cookie)

    def message(self, response):
        return json.loads(response.text)["message"]

    def link(self):
        return self.sent[0][0]["target_url"].split(":8080", 1)[1]

    def test_refusals_say_why_and_send_nothing(self):
        self.assertEqual(self.fetch("nobody").status, 422)
        self.assertEqual(self.message(self.fetch("nobody")), "nobody does not have that video")
        self.assertEqual(self.fetch(filename="other.mp4").status, 422)
        self.assertEqual(self.fetch(filename="../film.mp4").status, 400)
        self.assertEqual(self.fetch(device_id="remote-leader").status, 400)
        with patch.object(controller, "_find_media_path", lambda name: self.media / name):
            self.assertEqual(self.message(self.fetch()), "This computer already has it")
        self.free = 210_000_000
        self.assertEqual(
            self.message(self.fetch()),
            "Not enough space on this computer: it needs 580 MB and has 210 MB free.",
        )
        self.assertEqual(self.sent, [])
        self.assertEqual(controller.fetch_jobs, {})

    def test_a_copy_already_running_is_not_started_twice(self):
        self.assertEqual(self.fetch().status, 202)
        self.assertEqual(self.message(self.fetch()), "It is already being copied")
        self.assertEqual(len(self.sent), 1)

    def test_the_screen_is_sent_a_signed_link_and_a_job_is_recorded(self):
        self.assertEqual(self.fetch().status, 202)
        message, kwargs = self.sent[0]
        self.assertEqual(kwargs, {"target_pi": "wall"})
        self.assertEqual(
            {key: message[key] for key in ("type", "filename", "target_device_id")},
            {"type": "file_send_request", "filename": "film.mp4", "target_device_id": "wall"},
        )
        self.assertTrue(message["target_url"].startswith("http://192.0.2.7:8080/api/media/receive?"))
        self.assertTrue(self.login.is_link(self.link()))
        job = controller.fetch_jobs["film.mp4"]
        self.assertEqual((job["device_id"], job["status"], job["total"]), ("wall", "waiting", 580_000_000))
        self.assertIn("film.mp4", controller.build_ui_state()["fetch_jobs"])

    def test_receive_needs_the_link_and_a_waiting_job(self):
        self.assertEqual(self.ask("PUT", "/api/media/receive?filename=film.mp4", raw=b"x").status, 401)
        self.fetch()
        link = self.link()
        self.assertEqual(self.ask("PUT", link[:-3] + "abc", raw=b"film").status, 401)
        self.assertEqual(self.ask("PUT", link.replace("/api/media/receive", "/api/media/upload"), raw=b"x").status, 401)
        self.assertEqual(self.ask("PUT", link.replace("film.mp4", "other.mp4"), raw=b"x").status, 401)
        controller.fetch_jobs["film.mp4"]["status"] = "copying"
        self.assertEqual(self.ask("PUT", link, raw=b"film").status, 403)
        self.assertEqual(list(self.media.iterdir()), [])

    def test_receive_with_no_job_is_refused_even_with_a_good_link(self):
        link = self.login.link("/api/media/receive", filename="film.mp4")
        self.assertEqual(self.ask("PUT", link, raw=b"film").status, 403)

    def test_a_whole_copy_lands_under_its_name(self):
        self.fetch()
        response = self.ask("PUT", self.link(), raw=b"film" * 1000)
        self.assertEqual(response.status, 200)
        self.assertEqual((self.media / "film.mp4").read_bytes(), b"film" * 1000)
        self.assertEqual([p.name for p in self.media.iterdir()], ["film.mp4"])
        job = controller.fetch_jobs["film.mp4"]
        self.assertEqual((job["status"], job["bytes"], job["total"]), ("done", 4000, 4000))
        self.assertEqual(self.scans, [True])

    def test_a_short_copy_leaves_nothing_and_says_so(self):
        self.fetch()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.putrequest("PUT", self.link(), skip_host=True)
        connection.putheader("Host", self.OUTSIDE)
        connection.putheader("Content-Length", "100")
        connection.endheaders()
        connection.send(b"only some")
        connection.sock.shutdown(1)
        connection.getresponse().read()
        connection.close()
        self.assertEqual(list(self.media.iterdir()), [])
        job = controller.fetch_jobs["film.mp4"]
        self.assertEqual(job["status"], "error")
        self.assertIn("stopped", job["error"])

    def test_a_screen_that_never_answers_gives_an_error_and_old_jobs_go(self):
        self.fetch()
        job = controller.fetch_jobs["film.mp4"]
        job["started"] -= controller.FETCH_WAIT_SECONDS + 1
        shown = controller.fetch_jobs_now()["film.mp4"]
        self.assertEqual(shown["status"], "error")
        self.assertEqual(shown["error"], "wall did not send it. It may run an older kSync.")
        job["finished"] -= controller.FETCH_KEEP_SECONDS + 1
        self.assertEqual(controller.fetch_jobs_now(), {})
        self.assertEqual(self.fetch().status, 202)


class Receiver(BaseHTTPRequestHandler):
    got = {}

    def do_PUT(self):
        length = int(self.headers["Content-Length"])
        Receiver.got = {
            "path": self.path, "type": self.headers["Content-Type"], "body": self.rfile.read(length),
        }
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class TestSend(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.film = Path(folder.name) / "film.mp4"
        self.film.write_bytes(b"0123456789" * 50)
        secret = Path(folder.name) / "notes.txt"
        secret.write_text("private")
        self.manager = SimpleNamespace(list_videos=lambda: [
            {"name": "film.mp4", "path": str(self.film)},
            {"name": "../notes.txt", "path": str(secret)},
        ])
        self.server = HTTPServer(("127.0.0.1", 0), Receiver)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/media/receive?filename=film.mp4&pass=x"

    def test_only_a_video_in_the_list_is_found(self):
        self.assertEqual(media_send.find_film(self.manager, "film.mp4"), str(self.film))
        for name in ("notes.txt", "../notes.txt", "other.mp4", "/etc/passwd", None):
            with self.subTest(name=name):
                self.assertIsNone(media_send.find_film(self.manager, name))

    def test_the_bytes_arrive_with_their_length(self):
        status = media_send.send_file(str(self.film), self.url, chunk=64)
        self.assertEqual(status, 200)
        self.assertEqual(Receiver.got["body"], self.film.read_bytes())
        self.assertEqual(Receiver.got["type"], "application/octet-stream")
        self.assertIn("filename=film.mp4", Receiver.got["path"])

    def test_a_request_for_another_file_sends_nothing(self):
        Receiver.got = {}
        media_send.handle_send_request(self.manager, {"filename": "notes.txt", "target_url": self.url}, "test")
        media_send.handle_send_request(self.manager, {"filename": "other.mp4", "target_url": self.url}, "test")
        time.sleep(0.2)
        self.assertEqual(Receiver.got, {})

    def test_a_request_for_a_listed_video_sends_it(self):
        Receiver.got = {}
        media_send.handle_send_request(self.manager, {"filename": "film.mp4", "target_url": self.url}, "test")
        for _ in range(50):
            if Receiver.got:
                break
            time.sleep(0.05)
        self.assertEqual(Receiver.got["body"], self.film.read_bytes())


if __name__ == "__main__":
    unittest.main()
