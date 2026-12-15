"""A device hears every 'fetch this file' twice (the controller sends each command
straight to it and as a broadcast). It must fetch once: two downloads writing one
file scrambled a 600 MB video on the mini PC (2026-12-15)."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

sys.modules.setdefault("vlc", MagicMock())
sys.modules.setdefault("gi", MagicMock())
sys.modules.setdefault("gi.repository", MagicMock())

import collaborator  # noqa: E402
import leader  # noqa: E402
from networking.transfers import start_once  # noqa: E402

PAYLOAD = bytes(range(256)) * 4096  # 1 MiB, every byte position distinct mod 256
NOTIFY = {"type": "file_upload_notify", "filename": "clip.mp4",
          "source_url": "http://10.0.0.1:8080/api/media/download?filename=clip.mp4"}


def wait_for(condition, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class SlowResponse:
    """Serves PAYLOAD (or the asked-for range of it). The first piece goes at once,
    the rest waits for `go`, so a second request lands mid-download, as on the mini PC."""

    def __init__(self, request, go):
        rng = request.get_header("Range") if hasattr(request, "get_header") else None
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        self.body = PAYLOAD[start:]
        self.status = 206 if start else 200
        self.headers = {"Content-Length": str(len(self.body))}
        self.go = go
        self.offset = 0
        self.reads = 0

    def read(self, size=-1):
        if self.reads:
            self.go.wait(3)
        self.reads += 1
        piece = self.body[self.offset:self.offset + (size if size > 0 else len(self.body))]
        self.offset += len(piece)
        return piece

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class StartOnceTests(unittest.TestCase):
    def test_a_repeat_is_dropped_while_the_first_runs(self):
        release, ran = threading.Event(), []

        def work():
            ran.append(1)
            release.wait(3)

        self.assertTrue(start_once("t:a", work))
        self.assertTrue(wait_for(lambda: ran))
        self.assertFalse(start_once("t:a", work))
        release.set()
        self.assertTrue(wait_for(lambda: start_once("t:a", lambda: ran.append(2))))
        self.assertTrue(wait_for(lambda: 2 in ran))
        self.assertEqual(ran.count(1), 1)

    def test_other_files_are_not_held_up(self):
        release = threading.Event()
        self.assertTrue(start_once("t:b", lambda: release.wait(3)))
        try:
            done = threading.Event()
            self.assertTrue(start_once("t:c", done.set))
            self.assertTrue(done.wait(3))
        finally:
            release.set()

    def test_a_failure_frees_the_name(self):
        def boom():
            raise RuntimeError("network gone")

        with patch("threading.excepthook"):
            self.assertTrue(start_once("t:d", boom))
            self.assertTrue(wait_for(lambda: start_once("t:d", lambda: None)))


class FetchTwiceTests(unittest.TestCase):
    """The leader and a collaborator each, given the same notice twice in a row."""

    def run_twice(self, module, cls, extra):
        go = threading.Event()
        opened = []

        def urlopen(request, timeout=None):
            opened.append(request)
            return SlowResponse(request, go)

        with tempfile.TemporaryDirectory() as tmpdir:
            progress = []
            dummy = SimpleNamespace(
                video_manager=SimpleNamespace(
                    get_primary_video_dir=lambda: tmpdir,
                    trigger_background_scan=MagicMock(),
                ),
                _message_targets_this_device=lambda msg: True,
                _handle_file_list_request=MagicMock(),
                _send_transfer_progress=lambda name, status, host, **kw: progress.append(
                    (status, kw.get("bytes_done") or 0)),
                **extra,
            )
            handle = MethodType(cls._handle_file_upload_notify, dummy)
            with patch.object(module.urllib.request, "urlopen", side_effect=urlopen):
                handle(dict(NOTIFY), ("10.0.0.1", 5006))
                # The first piece is written (the file may not show it yet: Python buffers it).
                self.assertTrue(wait_for(lambda: any(done for _status, done in progress)))
                handle(dict(NOTIFY), ("10.0.0.2", 5006))  # the broadcast copy
                go.set()
                self.assertTrue(wait_for(lambda: any(status == "complete" for status, _done in progress)))
                time.sleep(0.1)  # a second download, if one started, would still be writing
            self.assertEqual(len(opened), 1)
            self.assertEqual((Path(tmpdir) / "clip.mp4").read_bytes(), PAYLOAD)

    def test_leader_fetches_once(self):
        self.run_twice(leader, leader.LeaderPi, {"config": SimpleNamespace(device_id="leader-1")})

    def test_collaborator_fetches_once(self):
        self.run_twice(collaborator, collaborator.CollaboratorPi,
                       {"config": SimpleNamespace(device_id="pi-1", remote_sync_mode="http")})


if __name__ == "__main__":
    unittest.main()
