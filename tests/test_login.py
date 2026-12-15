"""The web UI's login: who gets in, and who does not."""

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from remote import controller, login  # noqa: E402

PASSWORD = "a long password"


class TestLogin(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "login"
        self.login = login.Login(self.path)

    def test_nobody_gets_in_before_a_password_is_set(self):
        self.assertFalse(self.login.has_password)
        for guess in ("", None, PASSWORD):
            self.assertFalse(self.login.check(guess, "10.0.0.9"))
        self.assertFalse(self.login.is_session("9999999999.x"))

    def test_the_password_is_not_stored_and_only_the_owner_can_read_the_file(self):
        self.login.set_password(PASSWORD)
        self.assertNotIn(PASSWORD, self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["login"])

    def test_short_passwords_are_refused(self):
        for bad in ("", "seven77", None, 12345678, "x" * 201):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.login.set_password(bad)
        self.assertFalse(self.login.has_password)

    def test_right_and_wrong_passwords(self):
        self.login.set_password("Pässword 1")
        self.assertTrue(self.login.check("Pässword 1", "10.0.0.9"))
        self.assertFalse(self.login.check("pässword 1", "10.0.0.9"))

    def test_guessing_is_slowed_down_for_that_device_only(self):
        self.login.set_password(PASSWORD)
        for _ in range(login.FREE_TRIES):
            self.assertFalse(self.login.check("wrong wrong", "10.0.0.9"))
        with self.assertRaises(login.TooManyTries):
            self.login.check(PASSWORD, "10.0.0.9")
        self.assertTrue(self.login.check(PASSWORD, "10.0.0.10"))
        with patch.object(login.time, "monotonic", return_value=login.time.monotonic() + login.WAIT_SECONDS + 1):
            self.assertTrue(self.login.check(PASSWORD, "10.0.0.9"))

    def test_sessions_end(self):
        self.login.set_password(PASSWORD)
        token = self.login.new_session()
        self.assertTrue(self.login.is_session(token))
        self.assertTrue(login.Login(self.path).is_session(token), "must survive a restart")
        for forged in ("", None, token + "0", "9" + token, token.split(".")[0] + ".", "99999999999.é"):
            with self.subTest(forged=forged):
                self.assertFalse(self.login.is_session(forged))
        with patch.object(login.time, "time", return_value=login.time.time() + login.SESSION_SECONDS + 1):
            self.assertFalse(self.login.is_session(token))
        self.login.set_password("another password")
        self.assertFalse(self.login.is_session(token))

    def test_a_link_opens_one_thing_for_a_while(self):
        link = self.login.link("/api/media/download", filename="My film & more.mp4")
        self.assertTrue(self.login.is_link(link))
        self.assertFalse(self.login.is_link(link.replace("more", "less")))
        self.assertFalse(self.login.is_link(link.replace("media", "other")))
        self.assertFalse(self.login.is_link(link.split("&pass=")[0]))
        self.assertFalse(login.Login(self.path).is_link(link))
        with patch.object(login.time, "time", return_value=login.time.time() + login.LINK_SECONDS + 1):
            self.assertFalse(self.login.is_link(link))

    def test_only_a_browser_on_this_computer_is_local(self):
        self.assertTrue(login.is_this_computer("127.0.0.1", {"Host": "localhost:8080"}))
        self.assertTrue(login.is_this_computer("::1", {"Host": "[::1]:8080"}))
        for address, headers in (
            ("192.168.1.5", {"Host": "localhost:8080"}),
            ("127.0.0.1", {"Host": "evil.example:8080"}),
            ("127.0.0.1", {}),
            ("127.0.0.1", {"Host": "localhost:8080", "X-Forwarded-For": "192.168.1.5"}),
        ):
            with self.subTest(address=address, headers=headers):
                self.assertFalse(login.is_this_computer(address, headers))


class TestWebServer(unittest.TestCase):
    """Over real HTTP. A Host other than localhost stands for another device."""

    OUTSIDE = "192.168.1.2:8080"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.film = Path(folder.name) / "film.mp4"
        self.film.write_bytes(b"film")
        self.login = login.Login(Path(folder.name) / "login")
        self.sent = []
        for target, name, value in (
            (controller, "login", self.login),
            (controller, "_find_media_path", lambda name: self.film if name == "film.mp4" else None),
            (controller, "list_subtitle_files", lambda: []),  # this computer's own media folder is not under test
            (controller.command_manager, "send_command", lambda msg, **_: self.sent.append(msg)),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = controller.RobustRemoteServer(("127.0.0.1", 0), controller.RemoteHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None, host=OUTSIDE, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        connection.request(method, path, json.dumps(body) if body is not None else None, {"Host": host, **headers})
        response = connection.getresponse()
        response.text = response.read().decode(errors="replace")
        connection.close()
        return response

    def log_in(self, password=PASSWORD, **headers):
        response = self.ask("POST", "/api/login", {"password": password}, **headers)
        return response, (response.getheader("Set-Cookie") or "").split(";")[0]

    def test_everything_but_the_look_is_closed_to_other_devices(self):
        self.login.set_password(PASSWORD)
        for method, path in (
            ("GET", "/api/state"), ("GET", "/state"), ("GET", "/json"), ("GET", "/api/access"),
            ("GET", "/api/logs?device_id=remote-leader"), ("GET", "/api/thumbnail?filename=film.mp4"),
            ("GET", "/video_file"), ("GET", "/api/media/download?filename=film.mp4"),
            ("GET", "/api/media/convert-status?device_id=a"), ("GET", "/api/schedule/download?device_id=a"),
            ("DELETE", "/api/media?device_id=a&filename=film.mp4"),
            ("POST", "/api/play"), ("POST", "/play"), ("POST", "/api/stop"), ("POST", "/stop"),
            ("POST", "/api/config/save"), ("POST", "/api/device/update"), ("POST", "/api/media/upload"),
            ("POST", "/api/media/convert-and-upload?target_device_id=a"), ("POST", "/api/schedule/save"),
            ("POST", "/api/schedule/test"), ("POST", "/api/bulbs/find"), ("POST", "/api/bulbs/blink"), ("POST", "/api/login/password"), ("POST", "/no/such/thing"),
        ):
            with self.subTest(method=method, path=path):
                response = self.ask(method, path, {} if method == "POST" else None)
                self.assertEqual(response.status, 401)
                self.assertEqual(json.loads(response.text)["message"], "Log in first")
        self.assertEqual(self.sent, [])
        for path in ("/", "/classic"):
            response = self.ask("GET", path)
            self.assertEqual(response.status, 401)
            self.assertIn("login-form", response.text)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertEqual(self.ask("GET", "/static/css/app.css").status, 200)

    def test_without_a_password_only_this_computer_gets_in(self):
        self.assertEqual(self.ask("GET", "/api/state").status, 401)
        self.assertIn('data-password="unset"', self.ask("GET", "/").text)
        self.assertEqual(self.log_in()[0].status, 403)
        response = self.ask("POST", "/api/login/password", {"password": PASSWORD})
        self.assertEqual(response.status, 401, "the first password is set on this computer")
        self.assertFalse(self.login.has_password)

        self.assertEqual(self.ask("GET", "/api/state", host="localhost:8080").status, 200)
        response = self.ask("POST", "/api/login/password", {"password": PASSWORD}, host="localhost:8080")
        self.assertEqual(response.status, 200)
        self.assertTrue(self.login.has_password)

    def test_logging_in_and_out(self):
        self.login.set_password(PASSWORD)
        response, cookie = self.log_in("wrong wrong")
        self.assertEqual((response.status, cookie), (403, ""))
        response, cookie = self.log_in()
        self.assertEqual(response.status, 200)
        for word in ("HttpOnly", "SameSite=Lax", "Path=/"):
            self.assertIn(word, response.getheader("Set-Cookie"))
        self.assertEqual(self.ask("GET", "/api/state", Cookie=f"other=1; {cookie}").status, 200)
        self.assertEqual(self.ask("GET", "/api/state", Cookie="other=1; ksync_session=1.2").status, 401)
        self.assertIn("Max-Age=0", self.ask("POST", "/api/logout", {}, Cookie=cookie).getheader("Set-Cookie"))

    def test_guessing_gets_a_clear_answer(self):
        self.login.set_password(PASSWORD)
        for _ in range(login.FREE_TRIES):
            self.assertEqual(self.log_in("wrong wrong")[0].status, 403)
        self.assertEqual(self.log_in()[0].status, 429)

    def test_another_device_needs_the_old_password_to_change_it(self):
        self.login.set_password(PASSWORD)
        _, cookie = self.log_in()
        change = {"password": "a newer password"}
        self.assertEqual(self.ask("POST", "/api/login/password", change, Cookie=cookie).status, 403)
        response = self.ask("POST", "/api/login/password", {**change, "current": PASSWORD}, Cookie=cookie)
        self.assertEqual(response.status, 200)
        fresh = response.getheader("Set-Cookie").split(";")[0]
        self.assertEqual(self.ask("GET", "/api/state", Cookie=cookie).status, 401)
        self.assertEqual(self.ask("GET", "/api/state", Cookie=fresh).status, 200)

    def test_other_websites_cannot_press_buttons(self):
        """A page open in the same browser can send requests to localhost."""
        for origin in ("http://evil.example", "null", "http://localhost:9999"):
            with self.subTest(origin=origin):
                response = self.ask("POST", "/api/stop", {}, host="localhost:8080", Origin=origin)
                self.assertEqual(response.status, 403)
        self.assertEqual(self.sent, [])
        response = self.ask("POST", "/api/discover", {}, host="localhost:8080", Origin="http://localhost:8080")
        self.assertLess(response.status, 300)

    def test_screens_fetch_films_with_their_link(self):
        self.login.set_password(PASSWORD)
        link = self.login.link("/api/media/download", filename="film.mp4")
        self.assertEqual(self.ask("GET", link).text, "film")
        self.assertEqual(self.ask("GET", link, Range="bytes=2-").text, "lm")
        self.assertEqual(self.ask("GET", link.replace("/api/media/download", "/api/logs")).status, 401)
        self.assertEqual(self.ask("GET", self.login.link("/api/state")).status, 401)

    def test_screens_are_sent_links_that_work(self):
        self.login.set_password(PASSWORD)
        _, cookie = self.log_in()
        cue = {"time": 1, "protocol": "osc", "host": "10.0.0.5", "port": 9000, "address": "/a", "args": []}
        with tempfile.TemporaryDirectory() as drafts, \
                patch.object(controller, "SCHEDULE_DRAFT_DIR", Path(drafts)):
            self.ask("POST", "/api/schedule/save", {"device_id": "wall", "cues": [cue]}, Cookie=cookie)
            self.ask("POST", "/api/media/sync", {"device_id": "wall", "filename": "film.mp4"}, Cookie=cookie)
            links = {msg["type"]: msg["source_url"].split(":8080", 1)[1] for msg in self.sent if "source_url" in msg}
            self.assertEqual(set(links), {"schedule_update", "file_upload_notify"})
            self.assertEqual(json.loads(self.ask("GET", links["schedule_update"]).text)[0]["address"], "/a")
            self.assertEqual(self.ask("GET", links["file_upload_notify"]).text, "film")


if __name__ == "__main__":
    unittest.main()
