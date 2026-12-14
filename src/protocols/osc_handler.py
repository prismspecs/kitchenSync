#!/usr/bin/env python3
"""OSC output and timeline scheduling for kSync."""

from typing import Any, Dict, Optional

from core.logger import log_error, log_info, log_warning
from protocols.cue_scheduler import CueScheduler

try:
    from pythonosc import udp_client
    OSC_AVAILABLE = True
except ImportError:
    OSC_AVAILABLE = False


class OscHandler:
    """Send validated schedule cues to OSC receivers over UDP."""

    def __init__(self, host: str = "127.0.0.1", port: int = 9000):
        self.host = host
        self.port = port
        self.clients: Dict[tuple[str, int], Any] = {}

        if not OSC_AVAILABLE:
            log_warning("python-osc not installed. OSC control disabled.", component="osc")

    def _client_for(self, host: str, port: int) -> Optional[Any]:
        if not OSC_AVAILABLE:
            return None
        key = (host, port)
        if key not in self.clients:
            try:
                self.clients[key] = udp_client.SimpleUDPClient(host, port)
                log_info(f"OSC destination ready: {host}:{port}", component="osc")
            except Exception as exc:
                log_error(f"OSC destination setup failed for {host}:{port}: {exc}", component="osc")
                return None
        return self.clients[key]

    def send_cue(self, cue: Dict[str, Any]) -> bool:
        """Send one validated OSC cue. Returns whether it reached the client API."""
        host = cue.get("host", self.host)
        port = cue.get("port", self.port)
        address = cue.get("address", "/kitchensync/cue")
        args = cue.get("args", [])
        client = self._client_for(host, port)
        if not client:
            return False
        try:
            client.send_message(address, args)
            log_info(f"OSC sent: {host}:{port} {address} {args}", component="osc")
            return True
        except Exception as exc:
            log_error(f"OSC send error: {exc}", component="osc")
            return False


class OscScheduler(CueScheduler):
    def __init__(self, osc_handler: OscHandler):
        super().__init__(osc_handler, "osc")
