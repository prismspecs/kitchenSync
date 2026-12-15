#!/usr/bin/env python3
"""
kSync Leader - Main entry point for the Leader role.
Coordinates playback, broadcasts time sync, and manages collaborators.
"""

import functools
import json
import re
import sys
import os
import socket
import threading
import time
import argparse
import signal
import urllib.error
import urllib.request
from collections import deque
from urllib.parse import urlparse
from pathlib import Path
from typing import Any

# Add src to path
sys.path.insert(0, str(Path(__file__).parent / "src"))

from config.manager import ConfigManager
from video import get_video_driver
from video.subtitle_control import apply_subtitles, attach_subtitles, is_subtitle_only_update
from video.driver import PlayerState
from video.drivers.gst_driver import get_pi_model
from video.file_manager import VideoFileManager, is_film_name, is_subtitle_name
from networking.communication import SyncBroadcaster, CommandManager
from networking.media_send import handle_send_request
from networking.transfers import start_once
from networking.wifi_manager import WifiManager, start_leader_network_watchdog
from networking.captive_portal import CaptivePortalServer, WifiProvisioner
from core.schedule import LAYER_PROTOCOLS, Schedule, ScheduleError, validate_schedule, validate_schedule_cues
from core import SystemState, get_ntp_status
from core.logger import log_info, log_error, log_warning, enable_system_logging
from core.node_common import (
    install_startup_crash_logger,
    message_targets_this_device,
    start_device_update,
    read_recent_log,
)
from ui.displays import DisplayReport
from ui.interface import CommandInterface, StatusDisplay
from ui.window_manager import hide_mouse_cursor
from protocols.dmx_handler import DmxOutput, DmxScheduler, find_usb_dmx_port
from protocols.wiz_handler import WizOutput, WizScheduler, short_name
from protocols.midi_handler import MidiManager, MidiScheduler, find_serial_port, is_midi_cue
from protocols.osc_handler import OSC_AVAILABLE, OscHandler, OscScheduler


install_startup_crash_logger(Path(__file__).parent)


def transport_action(method):
    """One start, stop or Play at a time. Boot starts playback on the main
    thread while commands arrive on the listener's."""
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self._transport_lock:
            return method(self, *args, **kwargs)
    return locked


class LeaderPi:
    def __init__(self, config_file=None):
        # Load configuration
        self.config = ConfigManager(config_file)
        enable_system_logging(self.config.debug_mode or self.config.enable_system_logging)

        log_info("Starting kSync Leader...", component="leader")

        # Check and log NTP status
        ntp_status = get_ntp_status()
        if ntp_status.get("synced"):
            log_info(f"NTP status: Synchronized (stratum={ntp_status['stratum']}, offset={ntp_status['offset']:.6f}s)", component="leader")
        else:
            err = ntp_status.get("error")
            err_msg = f" ({err})" if err else ""
            log_warning(f"NTP status: Unsynchronized/Not configured{err_msg}", component="leader")

        # Core Components
        self._transport_lock = threading.RLock()
        self._recent_requests = deque(maxlen=32)
        self.system_state = SystemState()
        self.video_manager = VideoFileManager(self.config.video_file, self.config.usb_mount_point)
        self.schedule = Schedule(self.config.schedule_file)
        self.displays = DisplayReport()

        # Video Driver
        self.video_driver_name = "none"
        driver_name = self.config.video_driver
        try:
            self.video_player = get_video_driver(
                driver_name,
                debug_mode=self.config.debug_mode,
                enable_audio=self.config.enable_audio,
                config=self.config
            )
        except Exception as e:
            log_error(f"Exception initializing video driver '{driver_name}': {e}", component="leader")
            self.video_player = None

        if not self.video_player:
            log_warning(f"Failed to initialize primary video driver '{driver_name}'. Falling back to mock driver.", component="leader")
            driver_name = "mock"
            try:
                self.video_player = get_video_driver("mock", debug_mode=self.config.debug_mode, enable_audio=False)
            except Exception as e:
                log_error(f"Failed to load mock video driver fallback: {e}", component="leader")
                sys.exit(1)

        self.video_driver_name = driver_name
        attach_subtitles(self.video_player, self.config, self.video_manager.find_subtitle_file)

        # Initialize Networking
        self.sync_broadcaster = SyncBroadcaster(
            sync_port=self.config.getint("sync_port", 5005),
            tick_interval=self.config.tick_interval,
        )
        self.command_manager = CommandManager()

        # Cue outputs have no on/off settings: what the schedule contains
        # decides. OSC, DMX and bulbs go over the network and need no hardware here;
        # MIDI opens at Play (_prepare_midi).
        self.midi_manager = None
        self.midi_scheduler = None
        self.osc_handler = OscHandler()
        self.osc_scheduler = OscScheduler(self.osc_handler)
        self.dmx_output = DmxOutput()
        self.dmx_scheduler = DmxScheduler(self.dmx_output)
        self.wiz_output = WizOutput()
        self.wiz_scheduler = WizScheduler(self.wiz_output)
        # Look for the bulbs now, so that a cue at 0:00 finds them known.
        self.wiz_output.prepare(self.schedule.active_cues())

        self._load_video()

        # Register remote control handlers
        self.command_manager.register_handler("start", self._handle_start)
        self.command_manager.register_handler("remote_start", lambda msg, addr: self._handle_play_request())
        self.command_manager.register_handler("stop", self._handle_stop)
        self.command_manager.register_handler("remote_stop", lambda msg, addr: self.stop_system())
        self.command_manager.register_handler("remote_seek", lambda msg, addr: self.seek_video(str(msg.get("value", 0))))
        self.command_manager.register_handler("remote_set", lambda msg, addr: self.set_sync_param(msg.get("param"), msg.get("value")))
        self.command_manager.register_handler("config_request", lambda msg, addr: self._handle_config_request(msg, addr))
        self.command_manager.register_handler("config_update", lambda msg, addr: self._handle_config_update(msg, addr))
        self.command_manager.register_handler("discover", lambda msg, addr: self._handle_discover(msg, addr))
        self.command_manager.register_handler("device_update", lambda msg, addr: self._handle_device_update(msg, addr))
        self.command_manager.register_handler("log_request", lambda msg, addr: self._handle_log_request(msg, addr))
        self.command_manager.register_handler("file_list_request", lambda msg, addr: self._handle_file_list_request(msg, addr))
        self.command_manager.register_handler("file_delete_request", lambda msg, addr: self._handle_file_delete_request(msg, addr))
        self.command_manager.register_handler("file_upload_notify", lambda msg, addr: self._handle_file_upload_notify(msg, addr))
        self.command_manager.register_handler("file_send_request", lambda msg, addr: self._handle_file_send_request(msg))
        self.command_manager.register_handler("schedule_request", lambda msg, addr: self._handle_schedule_request(msg, addr))
        self.command_manager.register_handler("schedule_update", lambda msg, addr: self._handle_schedule_update(msg, addr))
        self.command_manager.register_handler("schedule_test", lambda msg, addr: self._handle_schedule_test(msg, addr))
        self.command_manager.register_handler("find_bulbs", lambda msg, addr: self._handle_find_bulbs(msg, addr))
        self.command_manager.register_handler("blink_bulb", lambda msg, addr: self._handle_blink_bulb(msg, addr))

        self.command_manager.start_listening()
        self.command_manager.start_latency_probing()

        # WiFi provisioning (docs/WIFI_PROVISIONING.md): setup portal +
        # watchdog that re-raises the hotspot if the venue network fails.
        self.captive_portal = None
        try:
            wifi_mgr = WifiManager()
            if wifi_mgr.available():
                provisioner = WifiProvisioner(self.config, self.command_manager, wifi_mgr)
                self.captive_portal = CaptivePortalServer(self.config, provisioner)
                self.captive_portal.start()
                start_leader_network_watchdog(
                    self.config, wifi_mgr, get_peer_silence=self._peer_silence_seconds
                )
        except Exception as e:
            log_warning(f"WiFi provisioning unavailable: {e}", component="leader")

    def _load_video(self) -> None:
        """Find the configured video and load it into the player."""
        self.video_path = self.video_manager.find_video_file()
        if self.video_path:
            abs_path = os.path.abspath(self.video_path)
            try:
                load_success = self.video_player.load(self.video_path)
                if not load_success:
                    raise RuntimeError("Driver load returned False")
                log_info(f"Leader Loaded: {abs_path}", component="leader")
                log_info(f"Video file basename (broadcasted): {Path(self.video_path).name}", component="leader")
            except Exception as e:
                log_error(f"Failed to load video '{abs_path}' under '{self.video_driver_name}' driver: {e}. Falling back to mock driver.", component="leader")
                try:
                    self.video_player = get_video_driver("mock", debug_mode=self.config.debug_mode, enable_audio=False)
                    self.video_player.load(self.video_path)
                    self.video_driver_name = "mock (fallback from gst)"
                    log_info(f"Leader Loaded (Mock fallback): {abs_path}", component="leader")
                except Exception as me:
                    log_error(f"Failed to load video on mock fallback driver: {me}", component="leader")
        else:
            log_error("No video file found in leader search paths!", component="leader")

    def _peer_silence_seconds(self):
        """Seconds since ANY collaborator was last heard, or None if none
        have ever registered (single-node installs must never revert)."""
        try:
            peers = self.command_manager.collaborators
            if not peers:
                return None
            return time.time() - max(info["last_seen"] for info in peers.values())
        except Exception:
            return None

    @staticmethod
    def _ip_is_local(ip: str) -> bool:
        """True if the IP is bound to one of this machine's own interfaces."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((ip, 0))
            s.close()
            return True
        except OSError:
            return False

    def _send_unicast(self, payload: dict, host: str) -> None:
        """Send a UDP message directly to a specific host (no broadcast)."""
        try:
            self.command_manager._ensure_send_socket()
            data = json.dumps(payload).encode()
            self.command_manager.control_sock.sendto(data, (host, self.command_manager.control_port))
            log_info(f"Unicast: sent {payload.get('type')} to {host}", component="leader")
        except Exception as e:
            log_warning(f"Unicast: FAILED to send {payload.get('type')} to {host}: {e}", component="leader")

    def _handle_discover(self, msg: dict, addr: tuple) -> None:
        log_info(f"Discover: request from {addr[0]}:{addr[1]}", component="leader")
        self._refresh_driver_name()
        is_optimized = False
        if self.video_path:
            try:
                is_optimized = self.video_manager.get_metadata(self.video_path).get("is_optimized", False)
            except Exception:
                pass
        response = {
            "type": "leader_announce",
            "device_id": self.config.device_id,
            "status": "leader",
            "video_file": Path(self.video_path).name if self.video_path else "",
            "video_driver": self.video_driver_name,
            "is_playing": self._is_playing(),
            "is_optimized": is_optimized,
            "pi_model": get_pi_model(),
            "displays": self.displays.read(self.config, Path(self.video_path).name if self.video_path else ""),
            # Last, so the position is as fresh as possible when it is sent.
            **self._film_report(),
        }
        self._send_unicast(response, addr[0])

    def _handle_device_update(self, msg: dict, addr: tuple) -> None:
        if not self._message_targets_this_device(msg):
            return
        start_device_update(component="leader")

    def _handle_log_request(self, msg: dict, addr: tuple) -> None:
        if not self._message_targets_this_device(msg):
            return

        response = {
            "type": "log_response",
            "device_id": self.config.device_id,
            "logs": read_recent_log(missing_note="No log file found on leader."),
        }
        self._send_unicast(response, addr[0])

    def _refresh_driver_name(self) -> None:
        if self.video_player is None:
            self.video_driver_name = "none"
            return
        driver_type = type(self.video_player).__name__
        if driver_type in ("GstDriver", "DisplaysDriver"):
            sink = getattr(self.video_player, "video_sink_name", None)
            self.video_driver_name = "gst (fakesink)" if sink == "fakesink" else "gst"
        elif driver_type == "MockVideoDriver":
            self.video_driver_name = "mock"
        else:
            self.video_driver_name = driver_type.lower()

    def _is_playing(self) -> bool:
        """True while a video is really playing, not merely asked to."""
        return bool(
            self.system_state.is_running
            and self.video_path
            and self.video_player.get_state() == PlayerState.PLAYING
        )

    def _film_report(self) -> dict:
        """Where the film is and how long it is, in seconds. None: not known."""
        position = duration = None
        others = {}
        try:
            others = self.video_player.display_positions()
            duration = self.video_player.get_duration() or None
            if self._is_playing():
                position = self.video_player.get_position()
                if position is not None and duration:
                    position %= duration
        except Exception as e:
            log_warning(f"Film position unavailable: {e}", component="leader")
        return {
            "position": None if position is None else round(position, 3),
            "duration": None if duration is None else round(duration, 3),
            "display_positions": others,
        }

    def _is_own_message(self, msg: dict) -> bool:
        """Our broadcasts come back to us; they are not requests."""
        return msg.get("leader_id") == self.config.device_id

    def _handle_start(self, msg: dict, addr: tuple) -> None:
        if not self._is_own_message(msg):
            self.start_system()

    def _handle_stop(self, msg: dict, addr: tuple) -> None:
        if not self._is_own_message(msg):
            self.stop_system()

    @transport_action
    def _handle_play_request(self) -> None:
        """Play means "I want to see it". If we believe we are running but
        nothing is playing, start over instead of doing nothing."""
        if self.system_state.is_running and not self._is_playing():
            # A seek or a loop can look paused for a moment.
            time.sleep(0.5)
            if not self._is_playing():
                log_warning("Play: running, but no video is playing. Starting again.", component="leader")
                self.stop_system()
        self.start_system()

    def _prepare_midi(self, cues: list) -> None:
        """Use the MIDI box if the schedule has MIDI cues and one is plugged
        in. It is reopened on every start, so it can be swapped while stopped."""
        if self.midi_manager:
            self.midi_manager.cleanup()
            self.midi_manager = None
            self.midi_scheduler = None
        port = find_serial_port() if any(is_midi_cue(cue) for cue in cues) else None
        if port:
            self.midi_manager = MidiManager(use_serial=True, serial_port=port)
            self.midi_scheduler = MidiScheduler(self.midi_manager)
            log_info(f"MIDI: using {port}", component="leader")

    def _cue_outputs(self) -> dict:
        """What cues can reach right now, for the web UI."""
        cues = self.schedule.get_cues()
        return {
            "osc": {
                "available": OSC_AVAILABLE,
                "cues": sum(cue.get("protocol") == "osc" for cue in cues),
            },
            "midi": {
                "device": find_serial_port() or "",
                "cues": sum(is_midi_cue(cue) for cue in cues),
            },
            "dmx": {
                "device": find_usb_dmx_port() or "",
                "cues": sum(cue.get("protocol") == "dmx" for cue in cues),
            },
            "wiz": {"cues": sum(cue.get("protocol") == "wiz" for cue in cues)},
        }

    @transport_action
    def start_system(self) -> None:
        """Start the synchronized playback system"""
        if self.system_state.is_running:
            log_info("System is already running", component="leader")
            return

        log_info("Launching kSync system...", component="leader")
        hide_mouse_cursor()

        # A video may have arrived since we last looked.
        if not self.video_path:
            self._load_video()

        # Start system state
        self.system_state.start_session()
        session_started = self.system_state.start_time
        cues = self.schedule.active_cues()

        # Load the saved schedule only at playback start. Editing a running
        # show must not mutate the protocol events already in flight.
        self._prepare_midi(cues)
        if self.midi_scheduler:
            self.midi_scheduler.load_schedule(cues)
        self.osc_scheduler.load_schedule(cues)
        self.dmx_output.forget_others(cues)
        self.dmx_scheduler.load_schedule(cues)
        self.wiz_output.prepare(cues)
        self.wiz_scheduler.load_schedule(cues)

        # Start video playback
        if self.video_path:
            log_info("Starting video playback...", component="video")
            try:
                self.video_player.play()
                self._refresh_driver_name()
                # If we are on a desktop with a display, try to make it fullscreen
                if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
                    self.video_player.set_fullscreen(True)
            except Exception as e:
                log_error(f"Exception starting video playback: {e}", component="leader")

        # Start networking
        def media_time_provider():
            try:
                base_time = self.video_player.get_position()
                if base_time is None:
                    return None
                # Broadcast raw media position only.
                # Latency compensation is now handled per-device on the
                # collaborator side using EWMA-smoothed one-way transport
                # latency, which is more accurate than a global RTT average.
                return base_time
            except Exception:
                return None

        self.sync_broadcaster.set_time_provider(media_time_provider)
        self.sync_broadcaster.set_duration_provider(self.video_player.get_duration)
        self.sync_broadcaster.leader_id = self.config.device_id
        self.sync_broadcaster.is_wall_clock = "fakesink" in self.video_driver_name or "mock" in self.video_driver_name
        peer_ip = (self.config.get("sync_peer_ip", "") or "").strip()
        if peer_ip and self._ip_is_local(peer_ip):
            log_error(
                f"Sync: sync_peer_ip {peer_ip} is THIS device's own address - collaborators would receive "
                f"no sync at all. Ignoring it and using broadcast. Set it to the COLLABORATOR's IP or remove it.",
                component="leader",
            )
            peer_ip = ""
        if peer_ip:
            log_warning(f"Sync: Using unicast to peer {peer_ip} over Ethernet (WiFi broadcast disabled)", component="leader")
            self.sync_broadcaster.set_unicast_targets([peer_ip], use_broadcast=False)
        self.sync_broadcaster.start_broadcasting(self.system_state.start_time)

        # Start protocol timelines on the leader only.
        video_duration = self.video_player.get_duration()
        if self.midi_scheduler:
            self.midi_scheduler.start_playback(video_duration)
        self.osc_scheduler.start_playback(video_duration)
        self.dmx_scheduler.start_playback(video_duration)
        self.wiz_scheduler.start_playback(video_duration)

        # Background loops belong to this session: without the second check, a
        # quick Stop then Play would leave the previous ones running as well.
        def session_active() -> bool:
            return self.system_state.is_running and self.system_state.start_time == session_started

        # Periodically send start command to collaborators
        def start_broadcast_loop():
            def build_start_command():
                cmd = {
                    "type": "start",
                    "video_file": Path(self.video_path).name if self.video_path else None,
                    "schedule": self.schedule.active_cues(),
                    "start_time": self.system_state.start_time,
                    "leader_id": self.config.device_id,
                    "debug_mode": self.config.debug_mode,
                    # NOTE: sync tuning is per-device config, NOT leader-pushed.
                    # A "sync_params" payload used to be broadcast here but no
                    # collaborator ever read it (removed 2026-07-07).
                }
                # Re-read base_time on every send: it changes whenever this
                # pipeline rebases (gapless-loop setup seek, EOS flush
                # fallback, manual seeks), and a stale value permanently
                # offsets any collaborator that joins with it.
                if getattr(self.config, "sync_mode", "udp") == "netclock" and hasattr(self.video_player, "get_pipeline_base_time"):
                    gst_base_time = self.video_player.get_pipeline_base_time()
                    if gst_base_time:
                        cmd["gst_base_time"] = gst_base_time
                        cmd["netclock_port"] = self.config.getint("netclock_port", 9997)
                return cmd

            # Send immediately on start
            self.command_manager.send_command(build_start_command())

            # Then much slower re-broadcast for late joiners (every 30s instead of 10s)
            while session_active():
                time.sleep(30.0)
                if session_active():
                    # Only broadcast (don't send direct to everyone again to reduce noise)
                    try:
                        self.command_manager._ensure_send_socket()
                        payload = json.dumps(build_start_command())
                        self.command_manager.control_sock.sendto(
                            payload.encode(), (self.command_manager.broadcast_ip, self.command_manager.control_port)
                        )
                    except Exception as e:
                        log_warning(f"Re-broadcast failed: {e}", component="leader")

        threading.Thread(target=start_broadcast_loop, daemon=True).start()

        # Protocol processing loop. OSC and DMX are intentionally leader-only to avoid
        # every collaborating player triggering the same external device.
        def protocol_cue_loop():
            while session_active():
                current_time = self.video_player.get_position()
                if current_time is not None:
                    if self.midi_scheduler:
                        self.midi_scheduler.process_cues(current_time)
                    self.osc_scheduler.process_cues(current_time)
                    self.dmx_scheduler.process_cues(current_time)
                    self.wiz_scheduler.process_cues(current_time)
                time.sleep(0.02)

        if cues:
            threading.Thread(target=protocol_cue_loop, daemon=True).start()

        log_info("System started successfully!", component="leader")

    @transport_action
    def stop_system(self) -> None:
        """Stop the synchronized playback system"""
        if not self.system_state.is_running:
            return

        log_info("Stopping kSync system...", component="leader")
        self.video_player.stop()
        self.sync_broadcaster.stop_broadcasting()
        if self.midi_scheduler:
            self.midi_scheduler.stop_playback()
        self.osc_scheduler.stop_playback()
        self.dmx_scheduler.stop_playback()
        self.wiz_scheduler.stop_playback()
        self.system_state.stop_session()
        self.command_manager.send_command({"type": "stop", "leader_id": self.config.device_id})
        log_info("System stopped", component="leader")

    def seek_video(self, time_str: str) -> None:
        """Seek the video to a specific time."""
        if not self.video_player:
            return
        try:
            seconds = float(time_str)
            log_info(f"Seeking video to {seconds} seconds...", component="leader")
            self.video_player.seek(seconds)
            if self.midi_scheduler:
                self.midi_scheduler.reset(seconds)
            self.osc_scheduler.reset(seconds)
            self.dmx_scheduler.reset(seconds)
            self.wiz_scheduler.reset(seconds)
        except Exception as e:
            log_error(f"An error occurred during seek: {e}", component="leader")

    def cleanup(self) -> None:
        """Clean up resources"""
        if self.system_state.is_running:
            self.stop_system()
        self.video_player.cleanup()
        self.command_manager.stop_listening()
        if self.captive_portal:
            self.captive_portal.stop()
        if self.midi_manager:
            self.midi_manager.cleanup()
        self.dmx_output.close()
        self.wiz_output.close()
        log_info("Cleanup completed", component="leader")

    def set_sync_param(self, param: str, value: Any) -> None:
        """Set a sync parameter live"""
        try:
            if param == "tick_interval":
                val = float(value)
                self.sync_broadcaster.tick_interval = val
                log_info(f"Sync interval set to {val}s", component="leader")
            elif hasattr(self.config, param):
                # ConfigManager handles internal type conversion for getboolean/getfloat
                # But here we are setting it directly on the config object if possible,
                # or just updating the internal config parser.
                self.config.set_param(param, value)
                log_info(f"Parameter {param} set to {value}", component="leader")
        except Exception as e:
            log_error(f"Failed to set parameter {param}: {e}", component="leader")

    def _handle_file_list_request(self, msg: dict, addr: tuple) -> None:
        """Reply with the local media list."""
        if not self._message_targets_this_device(msg):
            return

        response = {
            "type": "file_list_response",
            "device_id": self.config.device_id,
            "media": self.video_manager.list_videos(),
        }
        self._send_unicast(response, addr[0])

    def _handle_file_delete_request(self, msg: dict, addr: tuple) -> None:
        """Delete a local file and report updated list."""
        if not self._message_targets_this_device(msg):
            return

        filename = msg.get("filename")
        if filename:
            self.video_manager.delete_video(filename)

        # Always reply with updated list
        self._handle_file_list_request(msg, addr)

    def _send_transfer_progress(self, filename: str, status: str, host: str,
                                percent: float = 0.0, bytes_done: int = 0,
                                total: int = 0, error: str = "") -> None:
        """Report controller->leader transfer status to the remote UI."""
        self._send_unicast({
            "type": "download_progress",
            "device_id": self.config.device_id,
            "filename": filename,
            "status": status,
            "percent": round(percent, 1),
            "bytes": bytes_done,
            "total": total,
            "error": error,
        }, host)

    def _handle_file_send_request(self, msg: dict) -> None:
        """Send one of our videos to the controller, which asked for it."""
        if self._message_targets_this_device(msg):
            handle_send_request(self.video_manager, msg, "leader")

    def _handle_file_upload_notify(self, msg: dict, addr: tuple) -> None:
        """Pull a new media file from the remote controller over HTTP.

        Leaders own the cluster's media source, but in a controller-on-a-laptop
        setup the file arrives here first, so the leader needs the same
        transfer path collaborators have had.
        """
        if not self._message_targets_this_device(msg):
            return

        filename = msg.get("filename")
        source_url = msg.get("source_url")
        if not (is_film_name(filename) or is_subtitle_name(filename)) or not source_url:
            return
        safe_name = filename

        def download_task():
            host = addr[0]
            target_path = os.path.join(self.video_manager.get_primary_video_dir(), safe_name)
            if is_subtitle_name(safe_name) and os.path.exists(target_path):
                os.remove(target_path)  # small and often edited: never resume, always fetch whole
            self._send_transfer_progress(safe_name, "downloading", host)

            try:
                request = urllib.request.Request(source_url)
                existing_size = os.path.getsize(target_path) if os.path.exists(target_path) else 0
                if existing_size > 0:
                    request.add_header("Range", f"bytes={existing_size}-")

                with urllib.request.urlopen(request, timeout=30) as response:
                    status = response.status if hasattr(response, "status") else response.getcode()
                    content_length = int(response.headers.get("Content-Length", 0) or 0)

                    if status == 206:
                        mode = "ab"
                        downloaded = existing_size
                        total_size = existing_size + content_length
                    elif status == 416:
                        self.video_manager.trigger_background_scan(force=True)
                        self._handle_file_list_request(msg, addr)
                        self._send_transfer_progress(safe_name, "complete", host, percent=100.0)
                        return
                    else:
                        mode = "wb"
                        downloaded = 0
                        total_size = content_length

                    last_sent = 0.0
                    with open(target_path, mode) as handle:
                        while True:
                            buffer = response.read(1024 * 64)
                            if not buffer:
                                break
                            handle.write(buffer)
                            downloaded += len(buffer)
                            now = time.time()
                            if now - last_sent >= 0.5:
                                last_sent = now
                                percent = (downloaded / total_size * 100) if total_size else 0.0
                                self._send_transfer_progress(
                                    safe_name, "downloading", host,
                                    percent=percent, bytes_done=downloaded, total=total_size,
                                )

                if is_subtitle_name(safe_name):
                    apply_subtitles(self.video_player, self.config)  # read the new file
                self.video_manager.trigger_background_scan(force=True)
                self._handle_file_list_request(msg, addr)
                self._send_transfer_progress(
                    safe_name, "complete", host,
                    percent=100.0, bytes_done=downloaded, total=total_size,
                )
            except urllib.error.HTTPError as exc:
                if exc.code == 416:
                    self.video_manager.trigger_background_scan(force=True)
                    self._handle_file_list_request(msg, addr)
                    self._send_transfer_progress(safe_name, "complete", host, percent=100.0)
                else:
                    self._send_transfer_progress(safe_name, "error", host, error=str(exc))
            except Exception as exc:
                log_error(f"Upload download failed: {exc}", component="leader")
                self._send_transfer_progress(safe_name, "error", host, error=str(exc))

        if not start_once(f"fetch:{safe_name}", download_task):
            log_info(f"Already fetching {safe_name}; the repeated request is ignored", component="leader")

    def _schedule_write_path(self) -> Path:
        """Return the configured, local JSON schedule path or reject unsafe sources."""
        if self.schedule.usb_schedule_path:
            raise ScheduleError("The active schedule is provisioned from USB and cannot be edited remotely")
        configured = self.config.get("schedule_file", "schedule.json")
        path = Path(configured)
        if path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".json":
            raise ScheduleError("The schedule editor can write only a local .json schedule")
        return Path.cwd() / path

    def _send_schedule_response(self, kind: str, host: str, *, status: str,
                                cues: list | None = None, message: str = "") -> None:
        response = {
            "type": kind,
            "device_id": self.config.device_id,
            "status": status,
            "osc_enabled": OSC_AVAILABLE,
            "editable": not bool(self.schedule.usb_schedule_path),
            "message": message,
            "protocols": list(LAYER_PROTOCOLS),
        }
        if cues is not None:
            response["cues"] = cues
            # Also tells the editor that this version knows layers and DMX.
            response["layers"] = self.schedule.layers
        self._send_unicast(response, host)

    def _handle_schedule_request(self, msg: dict, addr: tuple) -> None:
        """Return the leader's active schedule to the remote controller."""
        if not self._message_targets_this_device(msg):
            return
        try:
            _, cues = validate_schedule(self.schedule.contents())
            self._send_schedule_response("schedule_state", addr[0], status="ok", cues=cues)
        except ScheduleError as exc:
            self._send_schedule_response("schedule_state", addr[0], status="error", message=str(exc))

    def _handle_schedule_update(self, msg: dict, addr: tuple) -> None:
        """Pull and atomically save a schedule prepared by the controller.

        Large cue lists must not travel inside UDP messages: they are stored at
        the controller and fetched over HTTP, using the same two-hop direction
        as media upload. The new schedule is deliberately used on next Play.
        """
        if not self._message_targets_this_device(msg) or self._is_repeat(msg):
            return
        source_url = msg.get("source_url")
        parsed = urlparse(source_url) if isinstance(source_url, str) else None
        if not parsed or parsed.scheme != "http" or parsed.hostname != addr[0]:
            self._send_schedule_response(
                "schedule_update_result", addr[0], status="error",
                message="Schedule source must be an HTTP URL on the requesting controller",
            )
            return

        def download_schedule():
            try:
                target = self._schedule_write_path()
                with urllib.request.urlopen(source_url, timeout=15) as response:
                    raw = response.read(25 * 1024)
                if len(raw) > 24 * 1024:
                    raise ScheduleError("Schedule download exceeds the 24 KiB limit")
                layers, cues = validate_schedule(json.loads(raw.decode("utf-8")))
                if layers is None:  # from an editor that does not know them
                    layers = self.schedule.layers
                saved = {"layers": layers, "cues": cues} if layers else cues
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
                with open(temporary, "w", encoding="utf-8") as handle:
                    json.dump(saved, handle, indent=2)
                    handle.write("\n")
                os.replace(temporary, target)
                self.schedule.layers, self.schedule.cues = layers, cues
                self.wiz_output.prepare(self.schedule.active_cues())
                log_info(f"Schedule updated with {len(cues)} cues; it will apply on next playback", component="leader")
                self._send_schedule_response(
                    "schedule_update_result", addr[0], status="ok", cues=cues,
                    message="Saved on leader; applies on next playback",
                )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, ScheduleError) as exc:
                log_error(f"Schedule update failed: {exc}", component="leader")
                self._send_schedule_response("schedule_update_result", addr[0], status="error", message=str(exc))
            except Exception as exc:
                log_error(f"Schedule download failed: {exc}", component="leader")
                self._send_schedule_response("schedule_update_result", addr[0], status="error", message="Could not retrieve schedule from controller")

        threading.Thread(target=download_schedule, daemon=True).start()

    def _handle_schedule_test(self, msg: dict, addr: tuple) -> None:
        """Send one cue without changing playback or the saved schedule."""
        if not self._message_targets_this_device(msg) or self._is_repeat(msg):
            return

        def try_cue():
            try:
                said = self._try_cue(validate_schedule_cues([msg.get("cue")])[0])
                self._send_schedule_response("schedule_test_result", addr[0], status="ok", message=said or "")
            except ScheduleError as exc:
                self._send_schedule_response("schedule_test_result", addr[0], status="error", message=str(exc))

        # Opening a MIDI box takes two seconds, and other commands should not wait.
        threading.Thread(target=try_cue, daemon=True).start()

    def _try_cue(self, cue: dict) -> str:
        """Raises ScheduleError, in words for the web page, if it was not sent.
        Returns what to tell the page when it went well, if that is more than "Sent"."""
        protocol = cue.get("protocol")
        if protocol == "wiz":
            return self._try_bulbs(cue)
        if protocol == "osc":
            if not self.osc_handler.send_cue(cue):
                raise ScheduleError(f"{cue['host']} cannot be reached")
        elif protocol == "dmx":
            if not self.dmx_output.send_cue(cue):
                raise ScheduleError(getattr(self.dmx_output, "last_error", "") or "The light box cannot be reached")
        else:
            if cue.get("type") == "control_change":
                raise ScheduleError("The MIDI box understands notes only")
            if not find_serial_port():
                raise ScheduleError("No MIDI box is plugged in")
            with self._transport_lock:
                if not self.midi_manager:
                    self._prepare_midi([cue])
                self.midi_manager.send_cue_message(cue)
        return ""

    def _try_bulbs(self, cue: dict) -> str:
        answered, silent, refused = self.wiz_output.try_cue(cue)
        if refused:
            raise ScheduleError("The bulbs refuse commands. In the WiZ app, open Settings, Security, and choose Allow all controls.")
        if not answered:
            if len(silent) == 1:  # one bulb: say which
                raise ScheduleError(self._did_not_answer(silent))
            raise ScheduleError("No bulb answered. Check that the bulbs are switched on and on the same network as this screen.")
        if silent:
            raise ScheduleError(self._did_not_answer(silent))
        if len(answered) == 1:
            return "The bulb answered."
        return "Both bulbs answered." if len(answered) == 2 else f"All {len(answered)} bulbs answered."

    @staticmethod
    def _did_not_answer(macs: list) -> str:
        names = [short_name(mac).removeprefix("Bulb ") for mac in macs]
        if len(names) == 1:
            return f"Bulb {names[0]} did not answer. Check that it is switched on."
        return f"Bulbs {', '.join(names[:-1])} and {names[-1]} did not answer. Check that they are switched on."

    def _handle_find_bulbs(self, msg: dict, addr: tuple) -> None:
        """Look for the WiZ bulbs on the network, for the Bulbs layer's list."""
        if not self._message_targets_this_device(msg) or self._is_repeat(msg):
            return

        def find():
            bulbs = self.wiz_output.find()
            self._send_unicast({"type": "bulbs_found", "device_id": self.config.device_id, "status": "ok", "bulbs": bulbs}, addr[0])

        threading.Thread(target=find, daemon=True).start()

    def _handle_blink_bulb(self, msg: dict, addr: tuple) -> None:
        """Blink one bulb, so that a person sees which one it is."""
        if not self._message_targets_this_device(msg) or self._is_repeat(msg):
            return
        mac = str(msg.get("mac", "")).lower().replace(":", "").replace("-", "")

        def blink():
            answer = {"type": "bulb_blinked", "device_id": self.config.device_id, "status": "ok"}
            if not re.fullmatch(r"[0-9a-f]{12}", mac) or not self.wiz_output.blink(mac):
                answer.update(status="error", message=self._did_not_answer([mac]) if len(mac) == 12 else "That is not a bulb address.")
            self._send_unicast(answer, addr[0])

        threading.Thread(target=blink, daemon=True).start()

    def _is_repeat(self, msg: dict) -> bool:
        """Commands arrive twice, directly and by broadcast. That is harmless
        for Play, but a cue tried out must not fire twice."""
        request_id = msg.get("request_id")
        if request_id is None:
            return False
        if request_id in self._recent_requests:
            return True
        self._recent_requests.append(request_id)
        return False

    def _message_targets_this_device(self, msg: dict) -> bool:
        return message_targets_this_device(msg, self.config.device_id)

    def _handle_config_request(self, msg: dict, addr: tuple) -> None:
        """Reply with current configuration."""
        if not self._message_targets_this_device(msg):
            return
        response = {
            "type": "config_state",
            "device_id": self.config.device_id,
            "role": "leader",
            "fields": self.config.get_editable_fields("leader"),
            "values": self.config.get_editable_values("leader"),
            "cue_outputs": self._cue_outputs(),
            "config_path": self.config.get_config_path() or "ksync.ini"
        }
        self.command_manager.send_command(response, target_pi=None)

    def _handle_config_update(self, msg: dict, addr: tuple) -> None:
        """Handle a configuration update from the remote controller."""
        # Config updates are broadcast (direct send + broadcast fallback), so
        # an update addressed to a collaborator also arrives here. Applying it
        # once overwrote this leader's ksync.ini with the collaborator's
        # entire config (role, device_id and all), demoting it to a second
        # collaborator on the next restart.
        if not self._message_targets_this_device(msg):
            return
        updates = msg.get("updates", {})
        log_info(f"Applying leader config updates: {sorted(updates)}", component="leader")

        def settings() -> dict:
            return {
                **self.config.get_editable_values("leader"),
                "display_mode": self.config.display_mode,
                "display_films": self.config.display_films,
                "display_loop": self.config.display_loop,
            }

        before = settings()
        self.config.clean_and_save_config("ksync.ini", updates, role="leader")

        # Subtitles change on the running player; nothing else needs to restart.
        if is_subtitle_only_update(updates):
            apply_subtitles(self.video_player, self.config)
            self.command_manager.send_command({
                "type": "config_update_result",
                "device_id": self.config.device_id,
                "status": "ok",
                "requires_restart": False,
            }, target_pi=None)
            return
        after = settings()
        changed = sorted(key for key in after if after[key] != before.get(key))

        response = {
            "type": "config_update_result",
            "device_id": self.config.device_id,
            "status": "ok",
            "requires_restart": False,
        }
        self.command_manager.send_command(response, target_pi=None)

        # Most settings are read once at startup, so restart kSync (not the
        # machine) whenever one really changed, as collaborators always have.
        # Nobody should have to be told to restart anything by hand.
        current_video = Path(self.video_path).name if self.video_path else ""
        video_changed = bool(updates.get("video_file")) and updates["video_file"] != current_video
        if changed or video_changed:
            log_info(f"Settings changed ({', '.join(changed) or 'video_file'}). Restarting...", component="leader")
            time.sleep(1)
            os.execv(sys.executable, [sys.executable, "kitchensync.py"])


def main():
    parser = argparse.ArgumentParser(description="kSync Leader Node")
    parser.add_argument("--config", dest="config_file", help="Path to config file")
    parser.add_argument("--debug", action="store_true", help="Enable debug mode")
    parser.add_argument("--auto", action="store_true", help="Start playback automatically")
    args = parser.parse_args()

    def signal_handler(sig, frame):
        if "leader_instance" in locals():
            leader_instance.cleanup()
        sys.exit(0)

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    try:
        leader_instance = LeaderPi(args.config_file)
        if args.debug:
            enable_system_logging(True)

        if args.auto:
            try:
                leader_instance.start_system()
            except Exception as e:
                log_error(f"Auto-start playback failed: {e}. Keeping leader process alive for remote Web UI command control.", component="leader")
            while True:
                time.sleep(1)
        else:
            interface = CommandInterface("kSync Leader")
            interface.register_command("start", leader_instance.start_system, "Start synchronized playback")
            interface.register_command("stop", leader_instance.stop_system, "Stop synchronized playback")
            interface.register_command("status", lambda: StatusDisplay.show_leader_status(
                leader_instance.system_state, leader_instance.command_manager.get_collaborators(), 0
            ), "Show system status")
            interface.register_command("set", leader_instance.set_sync_param, "Set sync parameter")
            interface.run()
        leader_instance.cleanup()
    except Exception as e:
        log_error(f"Fatal leader startup error: {e}", component="leader")
        time.sleep(30)
        sys.exit(1)


if __name__ == "__main__":
    main()
