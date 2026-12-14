#!/usr/bin/env python3
"""Regression tests for kSync networking."""

import json
import socket
import sys
import threading
import time
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from networking.communication import CommandListener, CommandManager, SyncBroadcaster, _hide_passwords


class TestMessageLog(unittest.TestCase):
    def test_passwords_stay_out_of_the_log(self):
        message = json.dumps({"updates": {"wifi_password": 'a"b\\', "hotspot_password": "hunter22", "kp": 2}})
        logged = _hide_passwords(message)
        self.assertEqual(
            json.loads(logged)["updates"], {"wifi_password": "***", "hotspot_password": "***", "kp": 2}
        )


class TestSyncBroadcaster(unittest.TestCase):
    def test_sync_resumes_after_stop_and_start(self):
        """Stop closed the socket and the next start reused it, so after one
        Stop and Play every tick failed and collaborators ran unsynced."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.bind(("127.0.0.1", 0))
            receiver.settimeout(2)
            broadcaster = SyncBroadcaster(
                sync_port=receiver.getsockname()[1], tick_interval=0.02, broadcast_ip="127.0.0.1"
            )
            for start_time in (time.time(), time.time() - 100):
                broadcaster.start_broadcasting(start_time)
                try:
                    tick = json.loads(receiver.recv(4096))
                    while tick["time"] < time.time() - start_time - 1:
                        tick = json.loads(receiver.recv(4096))
                    self.assertEqual(tick["type"], "sync")
                finally:
                    broadcaster.stop_broadcasting()


class TestCommandListener(unittest.TestCase):
    def test_large_start_command_is_received_intact(self):
        """Large start commands should not be truncated by the UDP receive buffer."""
        listener = CommandListener(control_port=0)
        received = {}
        message_seen = threading.Event()

        def callback(msg, _addr):
            received["msg"] = msg
            message_seen.set()

        listener.register_callback(callback)
        listener.start_listening()

        try:
            port = listener.control_sock.getsockname()[1]
            schedule = [
                {
                    "time": index * 0.5,
                    "note": 60 + (index % 12),
                    "velocity": 100,
                    "label": f"cue-{index:03d}",
                }
                for index in range(40)
            ]
            command = {
                "type": "start",
                "schedule": schedule,
                "start_time": time.time(),
                "debug_mode": True,
            }
            payload = json.dumps(command).encode()

            self.assertGreater(len(payload), 1024)

            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sender.sendto(payload, ("127.0.0.1", port))
            finally:
                sender.close()

            self.assertTrue(message_seen.wait(timeout=1.0))
            self.assertEqual(received["msg"]["type"], "start")
            self.assertEqual(received["msg"]["schedule"], schedule)
        finally:
            listener.stop_listening()


class TestDisplaysReport(unittest.TestCase):
    """What a follower says about its displays reaches the controller."""

    def test_travels_with_the_heartbeat(self):
        report = {"mode": "separate", "films": {"DP-1": "left.mp4"}, "list": []}
        listener, manager = CommandListener(), CommandManager()
        listener.send_message = lambda message: manager._handle_default_message(message, ("127.0.0.1", 5006))
        listener.send_heartbeat("collab-1", displays=report)
        self.assertEqual(manager.collaborators["collab-1"]["displays"], report)
        listener.send_heartbeat("collab-1")
        self.assertIsNone(manager.collaborators["collab-1"]["displays"])


class TestCommandManagerLatency(unittest.TestCase):
    def test_rtt_is_recorded_from_pong_only(self):
        manager = CommandManager()
        manager._ping_sent_at["collab-1"] = time.monotonic() - 0.05

        manager._handle_default_message(
            {"type": "heartbeat", "device_id": "collab-1", "status": "ready"},
            ("127.0.0.1", 5006),
        )
        self.assertEqual(manager.get_average_rtt(), 0.0)

        manager._ping_sent_at["collab-1"] = time.monotonic() - 0.05
        manager._handle_default_message(
            {"type": "pong", "device_id": "collab-1"},
            ("127.0.0.1", 5006),
        )

        self.assertGreater(manager.get_average_rtt(), 0.0)
        self.assertLess(manager.get_average_rtt(), 0.5)


class TestKernelTimestampExtraction(unittest.TestCase):
    def test_extract_timestamp_ns(self):
        from networking.communication import _extract_kernel_timestamp
        import struct
        # SO_TIMESTAMPNS (35): timespec (8 bytes sec, 8 bytes nsec on 64-bit)
        cmsg_data = struct.pack("qq", 1600000000, 500000000)
        ancdata = [(socket.SOL_SOCKET, 35, cmsg_data)]
        ts = _extract_kernel_timestamp(ancdata)
        self.assertEqual(ts, 1600000000.5)

    def test_extract_timestamp_us_64(self):
        from networking.communication import _extract_kernel_timestamp
        import struct
        # SO_TIMESTAMP (29): timeval (8 bytes sec, 8 bytes usec on 64-bit)
        cmsg_data = struct.pack("qq", 1600000000, 500000)
        ancdata = [(socket.SOL_SOCKET, 29, cmsg_data)]
        ts = _extract_kernel_timestamp(ancdata)
        self.assertEqual(ts, 1600000000.5)

    def test_extract_timestamp_us_32(self):
        from networking.communication import _extract_kernel_timestamp
        import struct
        # SO_TIMESTAMP (29): timeval (4 bytes sec, 4 bytes usec on 32-bit)
        cmsg_data = struct.pack("ii", 1600000000, 500000)
        ancdata = [(socket.SOL_SOCKET, 29, cmsg_data)]
        ts = _extract_kernel_timestamp(ancdata)
        self.assertEqual(ts, 1600000000.5)

    def test_extract_timestamp_none(self):
        from networking.communication import _extract_kernel_timestamp
        ancdata = [(socket.SOL_SOCKET, 999, b"invalid")]
        ts = _extract_kernel_timestamp(ancdata)
        self.assertIsNone(ts)


if __name__ == "__main__":
    unittest.main()