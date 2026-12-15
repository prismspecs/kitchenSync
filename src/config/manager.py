#!/usr/bin/env python3
"""
Configuration Management for kSync
Handles loading and managing configuration from various sources
"""

import configparser
import json
import os
import re
import subprocess
import uuid
from typing import Optional, Dict, Any

from core.logger import log_info, log_warning, log_error
from ui.displays import display_loop, display_mode, parse_films, parse_subtitles
from video.file_manager import is_subtitle_name


DEVICE_NAME_PREFIX = "ks-"
DEVICE_NAME_MAX = 24
DEVICE_NAME_RE = re.compile(r"^ks-[a-z0-9]+(?:-[a-z0-9]+)*$")

CPUINFO_PATH = "/proc/cpuinfo"
DEVICE_TREE_MODEL_PATH = "/proc/device-tree/model"
MACHINE_ID_PATH = "/etc/machine-id"


def is_device_name(value: Any) -> bool:
    """True for a name that follows the convention: ks- plus lowercase
    letters/digits with single hyphens, 24 characters at most."""
    return (
        isinstance(value, str)
        and len(value) <= DEVICE_NAME_MAX
        and DEVICE_NAME_RE.match(value) is not None
    )


# The config is UNIFIED: every key lives in the single [KITCHENSYNC] section.
# (configparser needs one section header; [DEFAULT] is only read as a legacy
# fallback for old files and is stripped on every save. The old two-section
# split let a stale [KITCHENSYNC] key shadow [DEFAULT] edits indefinitely.)
CONFIG_ROLE_KEYS = {
    "leader": {
        "role", "device_id", "overlay", "enable_system_logging", "enable_audio", "audio_output",
        "enable_caching", "crop_mode", "display_mode", "display_films", "display_loop",
        "subtitles_on", "subtitle_file", "display_subtitles",
        "video_file", "schedule_file", "video_driver", "sync_port", "tick_interval",
        "max_drift", "min_drift", "kp", "min_rate", "max_rate", "max_samples",
        "video_width", "video_height", "position_poll_interval", "remote_sync_mode",
        "emulated_render_lag", "sync_peer_ip", "sync_mode",
        "enable_deviation_log", "netclock_max_drift", "netclock_port",
        "cluster_name", "hotspot_password", "wifi_ssid", "wifi_password",
    },
    "collaborator": {
        "role", "device_id", "overlay", "enable_system_logging", "enable_audio",
        "enable_caching", "enable_latency_compensation", "crop_mode",
        "display_mode", "display_films", "display_loop",
        "subtitles_on", "subtitle_file", "display_subtitles",
        "video_file", "video_driver", "midi_port", "sync_port",
        "video_width", "video_height", "position_poll_interval", "remote_sync_mode", "sync_mode",
        "enable_deviation_log", "netclock_max_drift", "netclock_port", "video_offset",
        "cluster_name", "hotspot_password", "wifi_ssid", "wifi_password",
    },
    "bystander": {
        "role", "device_id", "overlay", "enable_system_logging",
        "cluster_name", "hotspot_password", "wifi_ssid", "wifi_password",
    },
}

EDITABLE_CONFIG_FIELDS = {
    "leader": [
        {"key": "device_id", "type": "string", "label": "Name", "default": None, "tooltip": "Starts with ks-, then letters, numbers and hyphens."},
        {"key": "role", "type": "choice", "label": "Role", "default": "leader", "options": ["leader", "collaborator", "bystander"], "tooltip": "Leader: Master clock and media server. Collaborator: Syncs to leader. Bystander: Idle, waits for provisioning."},
        {"key": "video_file", "type": "string", "label": "Video file", "default": "media/sync_test.mp4", "tooltip": "The video file to play. Searches USB first, then local media/ folder."},
        {"key": "schedule_file", "type": "string", "label": "Schedule file", "default": "schedule.json", "tooltip": "MIDI/OSC cue schedule file (.json or .mid)."},
        {"key": "enable_audio", "type": "bool", "label": "Enable Audio", "default": True, "tooltip": "Toggle audio playback on/off."},
        {"key": "audio_output", "type": "choice", "label": "Audio Output", "default": "hdmi", "options": ["hdmi", "headphone"], "tooltip": "Select audio destination: HDMI or the 3.5mm Headphone Jack."},
        {"key": "enable_caching", "type": "bool", "label": "Local Caching", "default": False, "tooltip": "If enabled, external USB videos will be copied to SD card for smoother playback."},
        {"key": "crop_mode", "type": "choice", "label": "Cropping Mode", "default": "letterbox", "options": ["letterbox", "crop-to-fill"], "tooltip": "Fit video to display. Letterbox: add black bars. Crop-to-fill: zoom and crop to fill without distortion."},
        {"key": "subtitles_on", "type": "bool", "label": "Subtitles", "default": False, "tooltip": "Show subtitles on every display of this screen."},
        {"key": "subtitle_file", "type": "string", "label": "Subtitle file", "default": "", "tooltip": "The .srt file for the film of this device, in the same folder as the videos. Empty: none."},
        {"key": "overlay", "type": "bool", "label": "Debug Overlay", "default": False, "tooltip": "Show real-time synchronization statistics as an on-screen video overlay."},
        {"key": "tick_interval", "type": "float", "label": "Sync Interval", "default": 0.02, "min": 0.02, "max": 5.0, "step": 0.01, "tooltip": "How often (seconds) to broadcast time sync messages. Lower = tighter sync but more network traffic."},
        {"key": "emulated_render_lag", "type": "float", "label": "Web UI Render Lag Offset", "default": 0.05, "min": 0, "max": 1.0, "step": 0.01, "tooltip": "Offset (seconds) to subtract from the Web UI time/preview to match physical screens (e.g. 0.05 = 50ms)."},
        {"key": "max_drift", "type": "float", "label": "Max Drift", "default": 0.15, "min": 0, "max": 10.0, "step": 0.05, "tooltip": "Maximum allowed sync deviation before a hard seek (jump) is forced."},
        {"key": "min_drift", "type": "float", "label": "Min Drift", "default": 0.005, "min": 0, "max": 1.0, "step": 0.001, "tooltip": "Minimum deviation to ignore (prevents jitter)."},
        {"key": "kp", "type": "float", "label": "P-Gain", "default": 2.0, "min": 0, "max": 10.0, "step": 0.05, "tooltip": "Proportional gain for playback speed adjustment. Higher = faster catchup."},
        {"key": "max_samples", "type": "int", "label": "Max Samples", "default": 3, "min": 1, "max": 100, "step": 1, "tooltip": "Number of sync samples to average for drift calculation."},
        {"key": "min_rate", "type": "float", "label": "Min Rate", "default": 0.9, "min": 0.01, "max": 1.0, "step": 0.01, "tooltip": "Minimum playback speed allowed for slow-down correction."},
        {"key": "max_rate", "type": "float", "label": "Max Rate", "default": 1.2, "min": 1.0, "max": 10.0, "step": 0.01, "tooltip": "Maximum playback speed allowed for catch-up correction."},
        {"key": "enable_system_logging", "type": "bool", "label": "Verbose logging", "default": False, "tooltip": "Enable detailed logging to kitchensync.log for troubleshooting."},
        {"key": "video_width", "type": "int", "label": "Video Width", "default": 0, "min": 0, "max": 7680, "step": 1, "tooltip": "Force video width (0 = auto/native, default)."},
        {"key": "video_height", "type": "int", "label": "Video Height", "default": 0, "min": 0, "max": 4320, "tooltip": "Force video height (0 = auto/native, default)."},
        {"key": "position_poll_interval", "type": "float", "label": "Position Poll Interval", "default": 0.05, "min": 0.01, "max": 1.0, "tooltip": "Frequency (seconds) for GStreamer position polling (default 0.05s / 20Hz)."},
        {"key": "remote_sync_mode", "type": "choice", "label": "Remote Sync Mode", "default": "http", "options": ["http", "rsync"], "tooltip": "Method to sync content from leader: http (standard Web UI download) or rsync (advanced folder sync)."},
        {"key": "sync_peer_ip", "type": "string", "label": "Sync Peer IP (Ethernet)", "default": "", "tooltip": "COLLABORATOR's IP for direct-cable unicast sync. Setting this DISABLES broadcast - leave empty on a normal router/switch network. Never set it to this device's own IP."},
        {"key": "enable_deviation_log", "type": "bool", "label": "Deviation CSV Log", "default": True, "tooltip": "Write per-tick sync deviation to logs/sync_deviation.csv (main diagnostic for sync quality)."},
        {"key": "sync_mode", "type": "choice", "label": "Sync Mode", "default": "udp", "options": ["udp", "netclock"], "tooltip": "udp: custom P-gain speed control. netclock: GStreamer native clock sync."},
        {"key": "cluster_name", "type": "string", "label": "Cluster Name", "default": "ksync", "tooltip": "Names this installation's private WiFi (kSync-<name>). Use distinct names for separate installations in the same building."},
        {"key": "hotspot_password", "type": "string", "label": "Cluster WiFi Password", "default": "kitchensync", "tooltip": "WPA2 password for the leader-hosted kSync network (min 8 characters)."},
        {"key": "wifi_ssid", "type": "string", "label": "Venue WiFi SSID", "default": "", "tooltip": "Optional: join this existing WiFi network instead of hosting a private one. Leave empty for the self-hosted kSync network."},
        {"key": "wifi_password", "type": "string", "label": "Venue WiFi Password", "default": "", "tooltip": "Password for the venue WiFi SSID above."},
    ],
    "collaborator": [
        {"key": "device_id", "type": "string", "label": "Name", "default": None, "tooltip": "Starts with ks-, then letters, numbers and hyphens."},
        {"key": "role", "type": "choice", "label": "Role", "default": "collaborator", "options": ["leader", "collaborator", "bystander"], "tooltip": "Leader: Master clock and media server. Collaborator: Syncs to leader. Bystander: Idle, waits for provisioning."},
        {"key": "video_file", "type": "string", "label": "Video file", "default": "media/sync_test.mp4", "tooltip": "Local video file to play when sync starts."},
        {"key": "enable_audio", "type": "bool", "label": "Enable Audio", "default": True, "tooltip": "Toggle audio playback on/off."},
        {"key": "audio_output", "type": "choice", "label": "Audio Output", "default": "hdmi", "options": ["hdmi", "headphone"], "tooltip": "Select audio destination: HDMI or the 3.5mm Headphone Jack."},
        {"key": "enable_caching", "type": "bool", "label": "Local Caching", "default": False, "tooltip": "If enabled, external USB videos will be copied to SD card for smoother playback."},
        {"key": "enable_latency_compensation", "type": "bool", "label": "Latency Compensation", "default": True, "tooltip": "Enable high-precision per-device latency compensation."},
        {"key": "crop_mode", "type": "choice", "label": "Cropping Mode", "default": "letterbox", "options": ["letterbox", "crop-to-fill"], "tooltip": "Fit video to display. Letterbox: add black bars. Crop-to-fill: zoom and crop to fill without distortion."},
        {"key": "midi_port", "type": "int", "label": "MIDI port", "default": 0, "min": 0, "max": 65535, "tooltip": "The index of the MIDI output port to use."},
        {"key": "subtitles_on", "type": "bool", "label": "Subtitles", "default": False, "tooltip": "Show subtitles on every display of this screen."},
        {"key": "subtitle_file", "type": "string", "label": "Subtitle file", "default": "", "tooltip": "The .srt file for the film of this device, in the same folder as the videos. Empty: none."},
        {"key": "overlay", "type": "bool", "label": "Debug Overlay", "default": False, "tooltip": "Show real-time synchronization statistics as an on-screen video overlay."},
        {"key": "video_width", "type": "int", "label": "Video Width", "default": 0, "min": 0, "max": 7680, "step": 1, "tooltip": "Force video width (0 = auto/native, default)."},
        {"key": "video_height", "type": "int", "label": "Video Height", "default": 0, "min": 0, "max": 4320, "tooltip": "Force video height (0 = auto/native, default)."},
        {"key": "position_poll_interval", "type": "float", "label": "Position Poll Interval", "default": 0.05, "min": 0.01, "max": 1.0, "tooltip": "Frequency (seconds) for GStreamer position polling (default 0.05s / 20Hz)."},
        {"key": "remote_sync_mode", "type": "choice", "label": "Remote Sync Mode", "default": "http", "options": ["http", "rsync"], "tooltip": "Method to sync content from leader: http (standard Web UI download) or rsync (advanced folder sync)."},
        {"key": "sync_mode", "type": "choice", "label": "Sync Mode", "default": "udp", "options": ["udp", "netclock"], "tooltip": "udp: custom P-gain speed control. netclock: GStreamer native clock sync."},
        {"key": "enable_deviation_log", "type": "bool", "label": "Deviation CSV Log", "default": True, "tooltip": "Write per-tick sync deviation to logs/sync_deviation.csv (main diagnostic for sync quality)."},
        {"key": "video_offset", "type": "float", "label": "Video Offset (s)", "default": 0.0, "min": -1.0, "max": 1.0, "step": 0.001, "tooltip": "Static offset for THIS device: positive = delay it relative to the leader. Use to dial out display-latency differences between screens (e.g. this screen appears 30ms ahead -> set 0.030)."},
        {"key": "cluster_name", "type": "string", "label": "Cluster Name", "default": "ksync", "tooltip": "Which installation's private WiFi to join (kSync-<name>). Must match the leader's Cluster Name."},
        {"key": "hotspot_password", "type": "string", "label": "Cluster WiFi Password", "default": "kitchensync", "tooltip": "WPA2 password of the leader-hosted kSync network. Must match the leader's."},
        {"key": "wifi_ssid", "type": "string", "label": "Venue WiFi SSID", "default": "", "tooltip": "Optional: join this existing WiFi network instead of the kSync private network."},
        {"key": "wifi_password", "type": "string", "label": "Venue WiFi Password", "default": "", "tooltip": "Password for the venue WiFi SSID above."},
    ],
    "bystander": [
        {"key": "device_id", "type": "string", "label": "Name", "default": None, "tooltip": "Starts with ks-, then letters, numbers and hyphens."},
        {"key": "role", "type": "choice", "label": "Role", "default": "bystander", "options": ["leader", "collaborator", "bystander"], "tooltip": "Leader: Master clock and media server. Collaborator: Syncs to leader. Bystander: Idle, waits for provisioning."},
        {"key": "overlay", "type": "bool", "label": "Debug Overlay", "default": False, "tooltip": "Show real-time synchronization statistics as an on-screen video overlay."},
    ],
}


def _new_parser() -> configparser.ConfigParser:
    """A "%" is an ordinary character here. By default configparser gives it a
    meaning, and a film or a WiFi password that contains one could not be saved
    and read back as missing."""
    return configparser.ConfigParser(interpolation=None)


class ConfigurationError(Exception):
    """Raised when configuration loading fails"""
    pass


class USBConfigLoader:
    """Handles USB drive configuration detection and loading"""

    @staticmethod
    def find_usb_mount_points() -> list[str]:
        """Find all mounted USB drives"""
        mount_points = []
        try:
            mount_result = subprocess.run(["mount"], capture_output=True, text=True)
            if mount_result.returncode == 0:
                for line in mount_result.stdout.split("\n"):
                    if "/media/" in line and (
                        "usb" in line.lower() or "sd" in line or "mmc" in line
                    ):
                        parts = line.split(" on ")
                        if len(parts) >= 2:
                            mount_point = parts[1].split(" type ")[0]
                            if os.path.exists(mount_point) and os.path.isdir(mount_point):
                                mount_points.append(mount_point)
        except Exception as e:
            print(f"Error checking USB drives: {e}")
        return mount_points

    @staticmethod
    def find_config_on_usb() -> Optional[str]:
        """Find ksync.ini on USB drives, prioritizing root."""
        mount_points = USBConfigLoader.find_usb_mount_points()
        # Prioritize root
        for mount_point in mount_points:
            config_path = os.path.join(mount_point, "ksync.ini")
            if os.path.exists(config_path):
                return config_path
        # Then subdirs (limit depth to 2 levels)
        for mount_point in mount_points:
            for root, dirs, files in os.walk(mount_point):
                depth = root[len(mount_point):].count(os.sep)
                if depth >= 1:
                    dirs.clear()
                if "ksync.ini" in files:
                    return os.path.join(root, "ksync.ini")
        return None

    @staticmethod
    def find_video_on_usb() -> Optional[Dict[str, str]]:
        """Find a video file on USB drives"""
        video_extensions = [".mp4", ".mov", ".mkv"]
        for mount_point in USBConfigLoader.find_usb_mount_points():
            for root, dirs, files in os.walk(mount_point):
                depth = root[len(mount_point):].count(os.sep)
                if depth >= 1:
                    dirs.clear()
                for file in files:
                    if any(file.lower().endswith(ext) for ext in video_extensions):
                        video_path = os.path.join(root, file)
                        log_info(f"Found video on USB: {video_path}", component="config")
                        return {"mount_point": mount_point, "video_file": file}
        return None

    @staticmethod
    def find_schedule_on_usb() -> Optional[str]:
        """Find a MIDI schedule file on USB drives"""
        schedule_files = ["schedule.json", "midi_schedule.json", "relay_schedule.json"]
        for mount_point in USBConfigLoader.find_usb_mount_points():
            for root, dirs, files in os.walk(mount_point):
                depth = root[len(mount_point):].count(os.sep)
                if depth >= 1:
                    dirs.clear()
                for file in files:
                    if file.lower() in [sf.lower() for sf in schedule_files]:
                        schedule_path = os.path.join(root, file)
                        log_info(f"Found schedule on USB: {schedule_path}", component="config")
                        return schedule_path
        return None


class ConfigManager:
    """Central configuration manager for kSync"""

    def __init__(self, config_file: Optional[str] = None):
        self.config = _new_parser()
        self.config_file = config_file
        self.usb_config_path = None
        self._usb_mount_point = None
        self._debug_mode_override = None
        self._default_device_id = None
        self.load_configuration()

    def load_configuration(self) -> None:
        """Load configuration from USB, file, or create defaults, then settle
        the screen's name in memory (nothing is written to disk here)."""
        self._load_sources()
        self._settle_device_name()

    def _settle_device_name(self) -> None:
        stored = self.get("device_id")
        settled = self.device_id
        if stored != settled:
            self.set_param("device_id", settled)
            log_info(f"Renamed {stored} to {settled}: screen names start with {DEVICE_NAME_PREFIX}", component="config")

    def _load_sources(self) -> None:
        # 1. Try USB prioritize root (via USBConfigLoader)
        self.usb_config_path = USBConfigLoader.find_config_on_usb()
        if self.usb_config_path:
            self.config.read(self.usb_config_path)
            self._usb_mount_point = os.path.dirname(self.usb_config_path)
            log_info(f"Loaded config from USB: {self.usb_config_path}", component="config")
            return

        # 2. Try specified config file
        if self.config_file and os.path.exists(self.config_file):
            self.config.read(self.config_file)
            log_info(f"Loaded config from: {self.config_file}", component="config")
            return

        # 3. Try finding video on USB to auto-configure as collaborator
        usb_video_info = USBConfigLoader.find_video_on_usb()
        if usb_video_info:
            log_info("No ksync.ini found, but video detected on USB. Auto-configuring collaborator.", component="config")
            self._create_default_config(role="collaborator", video_file=usb_video_info["video_file"])
            self._usb_mount_point = usb_video_info["mount_point"]
            return

        # 4. Fallback to bystander
        log_warning("No config file or USB found. Entering bystander mode.", component="config")
        self._create_default_config(role="bystander")

    def _create_default_config(self, role: str = "bystander", video_file: Optional[str] = None) -> None:
        """Create default configuration"""
        # Try to get stable hardware ID first
        device_id = self.default_device_id()

        self.config["KITCHENSYNC"] = {
            "role": role,
            "overlay": "false",
            "device_id": device_id,
            "video_file": video_file or "video.mp4",
            "video_driver": "gst",
            "enable_system_logging": "false",
            "tick_interval": "0.02",
            "audio_output": "hdmi",
            "crop_mode": "letterbox",
        }

        if self.config_file and not os.path.exists(self.config_file):
            try:
                with open(self.config_file, "w") as f:
                    self.config.write(f)
                log_info(f"Created default config file: {self.config_file}", component="config")
            except IOError as e:
                log_error(f"Could not write default config file: {e}", component="config")

    def get(self, key: str, default: Any = None, section: str = "KITCHENSYNC") -> Any:
        try:
            if section in self.config and key in self.config[section]:
                return self.config.get(section, key)
            if "DEFAULT" in self.config and key in self.config["DEFAULT"]:
                return self.config.get("DEFAULT", key)
            return default
        except Exception:
            return default

    def getboolean(self, key: str, default: bool = False, section: str = "KITCHENSYNC") -> bool:
        val = self.get(key, None, section)
        if val is None: return default
        return str(val).lower() in ("true", "yes", "1", "on")

    def getint(self, key: str, default: int = 0, section: str = "KITCHENSYNC") -> int:
        try: return int(self.get(key, default, section))
        except: return default

    def getfloat(self, key: str, default: float = 0.0, section: str = "KITCHENSYNC") -> float:
        try: return float(self.get(key, default, section))
        except: return default

    def update_local_config(self, target_file: str, updates: Dict[str, Any], section: str = "KITCHENSYNC") -> None:
        """Persist values into the unified [KITCHENSYNC] section.

        Any literal duplicate of an updated key in [DEFAULT] or a stray
        section is removed, so legacy two-section files converge to the
        unified layout and can never shadow an edit again.
        """
        local_config = _new_parser()
        if os.path.exists(target_file):
            local_config.read(target_file)

        if "KITCHENSYNC" not in local_config:
            local_config.add_section("KITCHENSYNC")

        for key, value in updates.items():
            local_config.set("KITCHENSYNC", key, str(value))
            for other_section in local_config.sections():
                if other_section != "KITCHENSYNC":
                    local_config.remove_option(other_section, key)
            try:
                local_config.remove_option("DEFAULT", key)
            except configparser.Error:
                pass

        with open(target_file, "w") as f:
            local_config.write(f)
        log_info(f"Updated {target_file}", component="config")

    @property
    def is_leader(self) -> bool:
        return self.get("role", "bystander").lower() == "leader"

    @property
    def is_bystander(self) -> bool:
        return self.get("role", "bystander").lower() == "bystander"

    def role_name(self) -> str:
        if self.is_leader: return "leader"
        if self.is_bystander: return "bystander"
        return "collaborator"

    def get_config_path(self) -> Optional[str]:
        return self.config_file or self.usb_config_path

    def get_editable_fields(self, role: Optional[str] = None) -> list[Dict[str, Any]]:
        return list(EDITABLE_CONFIG_FIELDS[role or self.role_name()])

    def get_editable_values(self, role: Optional[str] = None) -> Dict[str, Any]:
        values: Dict[str, Any] = {}
        for field in self.get_editable_fields(role):
            key = field["key"]
            ftype = field["type"]
            default = field.get("default")
            if ftype == "int": values[key] = self.getint(key, int(default) if default is not None else 0)
            elif ftype == "float": values[key] = self.getfloat(key, float(default) if default is not None else 0.0)
            elif ftype == "bool": values[key] = self.getboolean(key, bool(default) if default is not None else False)
            else: values[key] = self.get(key, str(default) if default is not None else "")
        return values

    def get_default_values(self, role: Optional[str] = None) -> Dict[str, Any]:
        # device_id has default None: a reset keeps this box's name
        # (clean_and_save_config falls back to the settled name).
        return {f["key"]: f.get("default") for f in self.get_editable_fields(role)}

    def clean_and_save_config(self, target_file: str, updates: Dict[str, Any], role: Optional[str] = None) -> None:
        """Rewrite the config as a single unified [KITCHENSYNC] section
        containing only the role's whitelisted keys."""
        role_name = role or self.role_name()
        cleaned = _new_parser()
        cleaned["KITCHENSYNC"] = {}

        # Determine if we are updating the current config
        is_current = (self.get_config_path() == target_file)

        if "device_id" in updates and updates["device_id"] is not None \
                and not is_device_name(updates["device_id"]):
            log_warning(f"Ignoring invalid device name {updates['device_id']!r}; keeping {self.device_id}", component="config")
            updates = {k: v for k, v in updates.items() if k != "device_id"}

        for k in sorted(CONFIG_ROLE_KEYS[role_name]):
            val = updates.get(k)
            if val is None:
                # Fallback to current (reads [KITCHENSYNC], then legacy [DEFAULT])
                val = self.device_id if k == "device_id" else self.get(k, None)
            if isinstance(val, dict):
                val = json.dumps(val, ensure_ascii=False)  # display_films, display_subtitles
            if val is not None:
                cleaned["KITCHENSYNC"][k] = str(val).lower() if isinstance(val, bool) else str(val)

        with open(target_file, "w") as handle:
            cleaned.write(handle)

        if is_current:
            self.config = cleaned

    def set_param(self, key: str, value: Any) -> None:
        # Live update internal object
        if "KITCHENSYNC" not in self.config: self.config["KITCHENSYNC"] = {}
        self.config["KITCHENSYNC"][key] = str(value).lower() if isinstance(value, bool) else str(value)

    @property
    def content_dir(self) -> str:
        return self._usb_mount_point or os.getcwd()

    @property
    def video_file(self) -> str: return self.get("video_file", "video.mp4")

    @property
    def schedule_file(self) -> str:
        usb_sched = USBConfigLoader.find_schedule_on_usb()
        return usb_sched or self.get("schedule_file", "schedule.json")

    @property
    def sync_peer_ip(self) -> str: return self.get("sync_peer_ip", "")

    @property
    def video_driver(self) -> str: return self.get("video_driver", "gst")

    # Read by collaborators only, and only when set by hand in ksync.ini. The
    # leader works out MIDI and OSC from the schedule and what is plugged in.
    @property
    def enable_midi(self) -> bool: return self.getboolean("enable_midi", False)

    @property
    def enable_osc(self) -> bool: return self.getboolean("enable_osc", False)

    @property
    def debug_mode(self) -> bool:
        if getattr(self, "_debug_mode_override", None) is not None:
            return self._debug_mode_override
        return self.getboolean("overlay", False)

    @debug_mode.setter
    def debug_mode(self, value: bool) -> None:
        self._debug_mode_override = value

    @property
    def crop_mode(self) -> str: return self.get("crop_mode", "letterbox")

    # With several displays on this device. Not among the editable fields: the
    # web UI sets them where videos are chosen (src/ui/displays.py).
    @property
    def display_mode(self) -> str: return display_mode(self.get("display_mode"))

    @property
    def display_films(self) -> Dict[str, str]: return parse_films(self.get("display_films"))

    # Subtitles: on or off for the whole screen; one file for the film of the
    # device, and one per display that plays a film of its own.
    @property
    def subtitles_on(self) -> bool: return self.getboolean("subtitles_on", False)

    @property
    def subtitle_file(self) -> str:
        name = self.get("subtitle_file", "") or ""
        return name if is_subtitle_name(name) else ""

    @property
    def display_subtitles(self) -> Dict[str, str]: return parse_subtitles(self.get("display_subtitles"))

    @property
    def display_loop(self) -> str: return display_loop(self.get("display_loop"))

    @property
    def device_id(self) -> str:
        stored = self.get("device_id")
        if is_device_name(stored):
            return stored
        return self.default_device_id()

    def default_device_id(self) -> str:
        if self._default_device_id is None:
            kind, code = self._get_hardware_id()
            self._default_device_id = f"{DEVICE_NAME_PREFIX}{kind}-{code}"
        return self._default_device_id

    def _get_hardware_id(self) -> tuple:
        """(kind, code): kind is "pi" on a Raspberry Pi, else "pc"; code is 4
        lowercase hex characters taken from the hardware."""
        serial = None
        try:
            with open(CPUINFO_PATH, "r") as f:
                for line in f:
                    if line.startswith("Serial"):
                        s = line.split(":", 1)[1].strip().lower()
                        if s and s.strip("0"):
                            serial = s
        except Exception:
            pass
        is_pi = serial is not None
        if not is_pi:
            try:
                with open(DEVICE_TREE_MODEL_PATH, "rb") as f:
                    is_pi = f.read().startswith(b"Raspberry Pi")
            except Exception:
                pass
        if serial and re.fullmatch(r"[0-9a-f]{4,}", serial):
            return "pi", serial[-4:]
        kind = "pi" if is_pi else "pc"
        try:
            node = uuid.getnode()
            if not (node >> 40) & 1:
                return kind, f"{node:012x}"[-4:]
        except Exception:
            pass
        try:
            with open(MACHINE_ID_PATH, "r") as f:
                mid = f.read().strip().lower()
            if re.fullmatch(r"[0-9a-f]{4,}", mid):
                return kind, mid[-4:]
        except Exception:
            pass
        return kind, os.urandom(2).hex()

    @property
    def usb_mount_point(self) -> Optional[str]: return self._usb_mount_point

    @property
    def enable_system_logging(self) -> bool: return self.getboolean("enable_system_logging", False)

    @property
    def tick_interval(self) -> float: return self.getfloat("tick_interval", 0.02)

    @property
    def audio_output(self) -> str: return self.get("audio_output", "hdmi")

    @property
    def sync_mode(self) -> str: return self.get("sync_mode", "udp")

    @property
    def max_drift(self) -> float: return self.getfloat("max_drift", 0.15)

    @property
    def min_drift(self) -> float: return self.getfloat("min_drift", 0.005)

    @property
    def kp(self) -> float: return self.getfloat("kp", 2.0)

    @property
    def min_rate(self) -> float: return self.getfloat("min_rate", 0.9)

    @property
    def max_rate(self) -> float: return self.getfloat("max_rate", 1.2)

    @property
    def max_samples(self) -> int: return self.getint("max_samples", 3)

    @property
    def enable_audio(self) -> bool: return self.getboolean("enable_audio", True)

    @property
    def enable_latency_compensation(self) -> bool: return self.getboolean("enable_latency_compensation", True)

    @property
    def enable_deviation_log(self) -> bool: return self.getboolean("enable_deviation_log", True)

    @property
    def video_offset(self) -> float: return self.getfloat("video_offset", 0.0)

    @property
    def latency_factor(self) -> float: return self.getfloat("latency_factor", 0.5)

    @property
    def enable_caching(self) -> bool: return self.getboolean("enable_caching", False)

    @property
    def video_width(self) -> int: return self.getint("video_width", 0)

    @property
    def video_height(self) -> int: return self.getint("video_height", 0)

    @property
    def position_poll_interval(self) -> float: return self.getfloat("position_poll_interval", 0.05)

    @property
    def remote_sync_mode(self) -> str: return self.get("remote_sync_mode", "http").lower()

    @property
    def cluster_name(self) -> str: return self.get("cluster_name", "ksync")

    @property
    def hotspot_password(self) -> str:
        # WPA2 requires >= 8 chars; an empty/short PSK would silently produce
        # an open or broken AP, so fall back to the default instead.
        psk = self.get("hotspot_password", "kitchensync")
        return psk if psk and len(psk) >= 8 else "kitchensync"

    @property
    def wifi_ssid(self) -> str: return self.get("wifi_ssid", "")

    @property
    def wifi_password(self) -> str: return self.get("wifi_password", "")

    @property
    def emulated_render_lag(self) -> float: return self.getfloat("emulated_render_lag", 0.05)
