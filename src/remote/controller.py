#!/usr/bin/env python3
import getpass
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse, unquote
import socket

# Add parent directory to path to allow importing from src
sys.path.append(str(Path(__file__).resolve().parent.parent))

from config.manager import ConfigManager, is_device_name
from core.logger import enable_system_logging, log_info, log_warning, log_file_paths
from core.schedule import ScheduleError, validate_schedule, validate_schedule_cues
from networking.communication import CommandManager, SyncBroadcaster
from remote.login import (
    SESSION_SECONDS, WAIT_SECONDS, Login, TooManyTries, is_from_another_site, is_this_computer,
)
from video.file_manager import VideoFileManager, is_film_name, is_subtitle_name
from video.subtitle_control import SUBTITLE_KEYS


@dataclass
class ClusterState:
    is_playing: bool = False
    video_pos: float = 0.0
    duration: float = 0.0
    master_start_time: float = 0.0
    is_master: bool = False
    current_video: str = ""


LOCAL_LEADER_ID = "remote-leader"

cluster_state = ClusterState()
config = ConfigManager("ksync_webui.ini")
# Only a stick with a ksync.ini on it belongs to the show.
video_manager = VideoFileManager(
    config.video_file,
    config.usb_mount_point if config.usb_config_path else None,
    scan_usb_drives=False,
)
command_manager = CommandManager()
sync_broadcaster = SyncBroadcaster()
sync_broadcaster.leader_id = LOCAL_LEADER_ID

# Its own file: ksync_webui.ini is in git. No .json ending, since those are
# offered as timelines.
login = Login(Path(".ksync_login"))
SESSION_COOKIE = "ksync_session"
# A screen can open these with the link it was sent, see Login.link.
LINKED_PATHS = {"/api/media/download", "/api/schedule/download", "/api/media/receive"}
MAX_JSON_BYTES = 1024 * 1024

# The browser never receives these. A save that sends the mask back means
# "unchanged".
SECRET_KEYS = {"wifi_password", "hotspot_password"}
SECRET_MASK = "••••••••"

config_snapshots: Dict[str, Dict[str, Any]] = {}
config_messages: Dict[str, Dict[str, Any]] = {}

# Log state caches
log_snapshots: Dict[str, str] = {}
log_events: Dict[str, threading.Event] = {}

# Media state cache
media_snapshots: Dict[str, List[Dict[str, Any]]] = {}

# Videos copied from a screen to this computer, by file name: {device_id,
# status waiting|copying|done|error, bytes, total, error, started, finished}.
fetch_jobs: Dict[str, Dict[str, Any]] = {}
fetch_lock = threading.Lock()
FETCH_WAIT_SECONDS = 30
FETCH_KEEP_SECONDS = 600
FETCH_SPARE_BYTES = 1024 ** 3
FETCH_CHUNK = 1024 * 1024
FETCH_STALL_SECONDS = 60


def _megabytes(count: float) -> str:
    return f"{count / 1_000_000:.0f} MB"


def fetch_jobs_now() -> Dict[str, Dict[str, Any]]:
    """A copy of the jobs. Sorts out the ones that waited too long for a
    screen to start, and forgets old finished ones."""
    now = time.time()
    with fetch_lock:
        for name, job in list(fetch_jobs.items()):
            if job["status"] == "waiting" and now - job["started"] > FETCH_WAIT_SECONDS:
                job.update(
                    status="error", finished=now,
                    error=f"{job['device_id']} did not send it. It may run an older kSync.",
                )
            elif job["status"] in ("done", "error") and now - job.get("finished", now) > FETCH_KEEP_SECONDS:
                del fetch_jobs[name]
        return {name: dict(job) for name, job in fetch_jobs.items()}


# ---------- Subtitles ----------
# .srt files sit beside the videos on this computer and are sent to every screen
# (they are a few KB). "<video stem>.<language>.srt" belongs to that video.

LANGUAGE_WORDS = {
    "en": "English", "de": "German", "zh": "Chinese", "fr": "French", "es": "Spanish",
    "ja": "Japanese", "it": "Italian", "pt": "Portuguese", "ru": "Russian", "ko": "Korean",
    "nl": "Dutch", "pl": "Polish", "sv": "Swedish", "da": "Danish", "fi": "Finnish",
    "no": "Norwegian", "nb": "Norwegian", "cs": "Czech", "tr": "Turkish", "uk": "Ukrainian",
    "el": "Greek", "he": "Hebrew", "ar": "Arabic", "hi": "Hindi", "hu": "Hungarian",
    "ro": "Romanian", "id": "Indonesian", "th": "Thai", "vi": "Vietnamese",
}
LANGUAGE_CODE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?")
MAX_SUBTITLE_BYTES = 2 * 1024 * 1024
WHISPER_MISSING = "Whisper is not installed on this computer. Run tools/setup_whisper.sh."
TRANSCRIBE_KEEP_SECONDS = 600
TRANSCRIBE_SCRIPT = Path(__file__).resolve().parent.parent / "subtitles" / "transcribe.py"
SPOKEN_FILE = ".spoken_languages.json"

# video name -> {status running|done|error, progress 0..1, error, started, finished}
transcribe_jobs: Dict[str, Dict[str, Any]] = {}
transcribe_lock = threading.Lock()


def whisper_python() -> Path:
    override = os.environ.get("KSYNC_WHISPER_PYTHON")
    return Path(override).expanduser() if override else Path.home() / ".local/share/ksync/whisper-venv/bin/python"


def language_words(code: str, name: str) -> str:
    """"German" for de; the code itself when unknown; the file name when there is none."""
    if not code:
        return name
    return LANGUAGE_WORDS.get(code.lower().split("-")[0], code)


def split_subtitle_name(name: str, video_names: List[str]) -> tuple:
    """(video, language code) of a subtitle file name. video is "" when no video
    on this computer has the stem it starts with; the code is "" without one."""
    base = name[: -len(".srt")]
    stems = {Path(video).stem: video for video in video_names}
    if base in stems:
        return stems[base], ""
    stem, _, code = base.rpartition(".")
    if stem in stems and LANGUAGE_CODE.fullmatch(code):
        return stems[stem], code
    if stem and LANGUAGE_CODE.fullmatch(code):
        return "", code
    return "", ""


def _subtitle_folders() -> List[str]:
    folders = [video_manager.get_primary_video_dir()]
    usb = getattr(video_manager, "usb_mount_point", None)
    folders += [usb] if usb else []
    folders += list(getattr(video_manager, "fallback_sources", []))
    return list(dict.fromkeys(folder for folder in folders if folder and os.path.isdir(folder)))


def spoken_languages() -> Dict[str, str]:
    try:
        data = json.loads((Path(video_manager.get_primary_video_dir()) / SPOKEN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_spoken_language(video: str, code: str) -> None:
    path = Path(video_manager.get_primary_video_dir()) / SPOKEN_FILE
    try:
        path.write_text(json.dumps({**spoken_languages(), video: code}), encoding="utf-8")
    except OSError as exc:
        log_warning(f"Could not note the spoken language of {video}: {exc}", component="remote")


def list_subtitle_files() -> List[Dict[str, Any]]:
    """Every subtitle file on this computer: name, video, language code, its words
    ("German"; the file name when it has no code), and spoken (the language of the
    voice in that video, as far as a transcription noted it)."""
    video_names = [item.get("name", "") for item in video_manager.list_videos()]
    spoken = spoken_languages()
    found: Dict[str, Dict[str, Any]] = {}
    for folder in _subtitle_folders():
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            if name in found or not is_subtitle_name(name) or not os.path.isfile(os.path.join(folder, name)):
                continue
            video, code = split_subtitle_name(name, video_names)
            found[name] = {
                "name": name,
                "video": video,
                "code": code,
                "language": language_words(code, name),
                "spoken": bool(video and code and spoken.get(video) == code),
            }
    return sorted(found.values(), key=lambda item: (item["video"] or "\uffff", item["language"].lower(), item["name"]))


def transcribe_jobs_now() -> Dict[str, Dict[str, Any]]:
    now = time.time()
    with transcribe_lock:
        for name, job in list(transcribe_jobs.items()):
            if job["status"] != "running" and now - job.get("finished", now) > TRANSCRIBE_KEEP_SECONDS:
                del transcribe_jobs[name]
        return {name: dict(job) for name, job in transcribe_jobs.items()}


def send_subtitle_file(device_id: str, name: str) -> None:
    """Tell one screen to fetch a subtitle file from this computer."""
    command_manager.send_command(
        {
            "type": "file_upload_notify",
            "filename": name,
            "source_url": _link_for_device(device_id, "/api/media/download", filename=name),
            "target_device_id": device_id,
        },
        target_pi=device_id,
    )


def screens_online() -> List[str]:
    return sorted(
        device_id for device_id, info in command_manager.get_collaborators().items()
        if info.get("online") and device_id != LOCAL_LEADER_ID
    )


def send_subtitles_to_screens(names: Optional[List[str]] = None, device_ids: Optional[List[str]] = None) -> None:
    """Send subtitle files (all of them by default) to screens (all online by default)."""
    names = [item["name"] for item in list_subtitle_files()] if names is None else names
    for device_id in (screens_online() if device_ids is None else device_ids):
        for name in names:
            send_subtitle_file(device_id, name)


def start_transcription(video: Any) -> Optional[str]:
    """Start Whisper on a video of this computer. Returns a sentence when it cannot."""
    if not is_film_name(video):
        return "That is not the name of a video."
    path = _find_media_path(video)
    if not path:
        return "This computer does not have that video."
    python = whisper_python()
    if not python.is_file():
        return WHISPER_MISSING
    with transcribe_lock:
        running = next((name for name, job in transcribe_jobs.items() if job["status"] == "running"), None)
        if running:
            return f"{running} is being transcribed. Wait until it is done."
        transcribe_jobs[video] = {"status": "running", "progress": 0.0, "error": "", "started": time.time()}
    threading.Thread(target=_run_transcription, args=(video, path, python), daemon=True).start()
    return None


def _finish_transcription(video: str, error: str = "") -> None:
    with transcribe_lock:
        transcribe_jobs[video].update(status="error" if error else "done", error=error, finished=time.time())


def _run_transcription(video: str, path: Path, python: Path) -> None:
    error, result = "", {}
    try:
        process = subprocess.Popen(
            [str(python), str(TRANSCRIBE_SCRIPT), str(path), str(path.parent)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        )
        stderr_tail: List[str] = []

        def keep_stderr() -> None:
            for line in process.stderr:
                stderr_tail.append(line)
                del stderr_tail[:-20]

        reader = threading.Thread(target=keep_stderr, daemon=True)
        reader.start()
        for line in process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if isinstance(message.get("progress"), (int, float)):
                with transcribe_lock:
                    transcribe_jobs[video]["progress"] = max(0.0, min(1.0, float(message["progress"])))
            elif "done" in message:
                result = message
            elif isinstance(message.get("error"), str):
                error = message["error"]
        process.wait()
        reader.join(2)
        if not error and (process.returncode != 0 or not is_subtitle_name(result.get("done"))):
            log_warning(f"Transcribing {video} failed: {''.join(stderr_tail)[-500:]}", component="remote")
            error = "The transcription stopped without a result. Try again."
    except OSError as exc:
        log_warning(f"Could not start Whisper for {video}: {exc}", component="remote")
        error = WHISPER_MISSING
    if error:
        _finish_transcription(video, error)
        return
    code = str(result.get("language") or "")
    if code:
        remember_spoken_language(video, code)
    _finish_transcription(video)
    try:
        send_subtitles_to_screens([result["done"]])
    except Exception as exc:  # the file is made either way
        log_warning(f"Could not send {result['done']} to the screens: {exc}", component="remote")


def check_subtitle_update(updates: Any) -> Optional[str]:
    """None when this is a subtitle-only update the screens accept, else why not."""
    if not isinstance(updates, dict) or not updates:
        return "Nothing to change."
    if not set(updates) <= SUBTITLE_KEYS:
        return "Subtitle settings are saved on their own."
    if "subtitles_on" in updates and not isinstance(updates["subtitles_on"], bool):
        return "Subtitles are on or off."
    name = updates.get("subtitle_file", "")
    if "subtitle_file" in updates and name != "" and not is_subtitle_name(name):
        return "That is not the name of a subtitle file."
    if "display_subtitles" in updates:
        try:
            files = json.loads(updates["display_subtitles"]) if isinstance(updates["display_subtitles"], str) else None
        except ValueError:
            files = None
        if not isinstance(files, dict) or not all(
            isinstance(display, str) and display and is_subtitle_name(file) for display, file in files.items()
        ):
            return "That is not a list of subtitle files."
    return None


def screens_with_subtitles() -> List[str]:
    """Online screens that run a kSync with subtitles. An older one would restart on
    a subtitle setting, so it is left alone."""
    return [
        device_id for device_id in screens_online()
        if any(field.get("key") == "subtitles_on" for field in config_snapshots.get(device_id, {}).get("fields") or [])
    ]


def send_subtitle_update(device_id: str, updates: Dict[str, Any]) -> None:
    """Always its own config_update: any other key in it restarts the screen."""
    command_manager.send_command(
        {"type": "config_update", "target_device_id": device_id, "updates": updates},
        target_pi=device_id,
    )


# Leader schedule state. Drafts live in ignored media storage so the web UI can
# serve them to the leader over HTTP instead of fragmenting a large schedule in UDP.
# (device id, type of answer) -> who waits for it.
schedule_answers: Dict[tuple, "queue.SimpleQueue[Dict[str, Any]]"] = {}
SCHEDULE_DRAFT_DIR = Path("media/.schedule_drafts")

# Conversion job tracking
@dataclass
class ConversionJob:
    device_id: str
    status: str = "queued"  # queued, converting, uploading, complete, error
    convert_progress: float = 0.0  # 0–100
    upload_progress: float = 0.0   # 0–100
    output_filename: str = ""
    error: str = ""
    source_filename: str = ""
    target_codec: str = ""

_conversion_jobs: Dict[str, ConversionJob] = {}
_conversion_jobs_lock = threading.Lock()
CONVERT_TMP = Path("media/.convert_tmp")
THUMBNAIL_DIR = Path("media/.thumbnails")
# "card" is the 16:9 tile. "wall" is the web UI's wallpaper: larger, and not
# padded, so a portrait film does not bring black bars with it.
THUMBNAIL_FILTERS = {
    "card": (
        "thumbnail,scale=640:360:force_original_aspect_ratio=decrease,"
        "pad=640:360:(ow-iw)/2:(oh-ih)/2"
    ),
    "wall": "thumbnail,scale=w='min(1600,iw)':h=-2",
}
_thumbnail_lock = threading.Lock()


# Leader -> Pi transfer tracking. Distinct from ConversionJob.upload_progress:
# this is populated from real "download_progress" beacons the collaborator
# sends while it streams the file, not an optimistic guess made the instant
# the notify command is fired.
@dataclass
class TransferJob:
    device_id: str
    filename: str = ""
    status: str = "transferring"  # transferring, complete, error
    percent: float = 0.0
    bytes_done: int = 0
    total_bytes: int = 0
    error: str = ""
    updated_at: float = 0.0

_transfer_jobs: Dict[str, TransferJob] = {}
_transfer_jobs_lock = threading.Lock()
TRANSFER_PROGRESS_TIMEOUT = 120  # seconds with no beacon before we give up waiting


def _get_transfer_job(device_id: str) -> Optional[TransferJob]:
    with _transfer_jobs_lock:
        return _transfer_jobs.get(device_id)


def _set_transfer_job(job: TransferJob) -> None:
    job.updated_at = time.time()
    with _transfer_jobs_lock:
        _transfer_jobs[job.device_id] = job


def _clear_transfer_job(device_id: str) -> None:
    with _transfer_jobs_lock:
        _transfer_jobs.pop(device_id, None)


def _find_real_leader() -> Optional[str]:
    """Return device_id of a Pi leader, or None if the web UI is the leader."""
    for device_id, snapshot in config_snapshots.items():
        if device_id == LOCAL_LEADER_ID:
            continue
        if snapshot.get("role") == "leader":
            return device_id
    return None


def _update_device(device_id: str) -> None:
    """Send a device_update command over UDP — the Pi handles git pull && reboot locally."""
    if device_id == LOCAL_LEADER_ID:
        log_info("Device update requested for leader — running locally", component="remote")

        def _do_update():
            repo = Path(__file__).resolve().parent.parent.parent
            try:
                subprocess.run(
                    ["git", "pull"],
                    cwd=str(repo), capture_output=True, text=True, timeout=30,
                )
            except Exception as e:
                log_warning(f"Leader update git pull failed: {e}", component="remote")
            subprocess.run(["sudo", "reboot"], capture_output=True)

        threading.Thread(target=_do_update, daemon=True).start()
    else:
        command_manager.send_command(
            {"type": "device_update", "target_device_id": device_id},
            target_pi=device_id,
        )
        log_info(f"Device update sent to {device_id}", component="remote")


def compute_latency_compensation(avg_rtt: float, enabled: bool, latency_factor: float) -> float:
    """Return the leader sync pre-advance in seconds."""
    if not enabled or avg_rtt <= 0:
        return 0.0
    return avg_rtt * latency_factor


def ask_leader(device_id: str, command: Dict[str, Any], answer: str, seconds: float) -> Optional[Dict[str, Any]]:
    """Send a command to a leader and wait for its answer. None: there was none."""
    waiting: "queue.SimpleQueue[Dict[str, Any]]" = queue.SimpleQueue()
    schedule_answers[(device_id, answer)] = waiting
    command_manager.send_command({**command, "target_device_id": device_id}, target_pi=device_id)
    try:
        return waiting.get(timeout=seconds)
    except queue.Empty:
        return None


def _schedule_draft_path(device_id: str) -> Path:
    if not isinstance(device_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", device_id):
        raise ValueError("Invalid device ID")
    return SCHEDULE_DRAFT_DIR / f"{device_id}.json"


RENAME_MEMORY_SECONDS = 600.0
BAD_NAME_MESSAGE = "A name starts with ks- and has only letters, numbers and hyphens, 24 characters at most."

# old name -> (new name, when asked). Asked for in the web UI, not yet seen.
requested_renames: Dict[str, tuple] = {}
# old name -> (new name, when it happened). Shown to the page for a while so it
# can follow the screen it had open.
recent_renames: Dict[str, tuple] = {}
_renames_lock = threading.Lock()


def _known_device_names() -> set:
    names = set(command_manager.collaborators) | set(config_snapshots)
    names.discard(LOCAL_LEADER_ID)
    return names


def check_rename(target_id: str, new_name: Any) -> Optional[str]:
    """None if the screen may take this name, else what to tell the person."""
    if not is_device_name(new_name):
        return BAD_NAME_MESSAGE
    if new_name in (_known_device_names() - {target_id}):
        return f"Another screen is already called {new_name}."
    return None


def request_rename(old_id: str, new_name: str) -> None:
    with _renames_lock:
        requested_renames[old_id] = (new_name, time.time())


def settle_renames() -> None:
    """Tidy up after screens that took a new name: drop the old tile, carry
    an unsaved timeline draft over, and remember the rename for a while."""
    now = time.time()
    found: Dict[str, str] = {}
    with _renames_lock:
        for old, (new, _when) in list(getattr(command_manager, "renamed", {}).items()):
            found[old] = new
            command_manager.renamed.pop(old, None)
        for old, (new, when) in list(requested_renames.items()):
            if now - when > RENAME_MEMORY_SECONDS:
                del requested_renames[old]
            elif new in command_manager.collaborators:
                found[old] = new
                del requested_renames[old]

        for old, new in found.items():
            if old == new or old == LOCAL_LEADER_ID or new == LOCAL_LEADER_ID:
                continue
            # a -> b is remembered and b -> c happens: a must point to c.
            for earlier, (target, when) in list(recent_renames.items()):
                if target == old:
                    recent_renames[earlier] = (new, now)
            recent_renames[old] = (new, now)
            command_manager.collaborators.pop(old, None)
            for cache in (config_snapshots, config_messages, media_snapshots):
                cache.pop(old, None)
            try:
                old_draft = _schedule_draft_path(old)
                new_draft = _schedule_draft_path(new)
                if old_draft.exists() and not new_draft.exists():
                    new_draft.parent.mkdir(parents=True, exist_ok=True)
                    old_draft.replace(new_draft)
            except (OSError, ValueError) as exc:
                log_warning(f"Could not carry the draft from {old} to {new}: {exc}", component="web")
            log_info(f"Screen {old} is now called {new}", component="web")

        for old, (new, when) in list(recent_renames.items()):
            if now - when > RENAME_MEMORY_SECONDS:
                del recent_renames[old]
        for old, (new, _when) in list(recent_renames.items()):
            if new == old:
                del recent_renames[old]


def _own_address(device_id: str = "") -> Optional[str]:
    """This computer's address as the device sees it, or None if offline."""
    known = command_manager.collaborators.get(device_id, {}).get("ip")
    # Connecting a UDP socket sends nothing. It only picks the way out. A venue
    # network may have no way to the internet, so the device comes first.
    for target in filter(None, (known, "8.8.8.8")):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.connect((target, 80))
                return sock.getsockname()[0]
            except OSError:
                continue
    return None


def _link_for_device(device_id: str, path: str, /, **query: str) -> Optional[str]:
    """Return a link with which the device can fetch one thing from here."""
    host = _own_address(device_id)
    return f"http://{host}:8080{login.link(path, **query)}" if host else None


TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"


def resolve_byte_range(range_header: str | None, file_size: int) -> tuple[int, int] | None:
    if not range_header:
        return None
    if file_size <= 0 or not range_header.startswith("bytes="):
        raise ValueError("Invalid range header")

    raw_range = range_header[6:].split(",", 1)[0].strip()
    start_text, separator, end_text = raw_range.partition("-")
    if separator != "-":
        raise ValueError("Invalid range header")

    if start_text == "":
        suffix_length = int(end_text)
        if suffix_length <= 0:
            raise ValueError("Invalid suffix range")
        if suffix_length >= file_size:
            return (0, file_size - 1)
        return (file_size - suffix_length, file_size - 1)

    start = int(start_text)
    end = file_size - 1 if end_text == "" else int(end_text)

    if start < 0 or start >= file_size or end < start:
        raise ValueError("Unsatisfiable range")

    return (start, min(end, file_size - 1))


def list_available_videos() -> list[str]:
    video_dir = Path("media")
    if not video_dir.exists():
        return []
    return sorted(
        file.name
        for file in video_dir.glob("*")
        if file.suffix.lower() in [".mp4", ".mov", ".mkv", ".hevc"]
    )


def list_available_schedules() -> list[str]:
    # Check current directory for JSON schedules
    return sorted(
        file.name
        for file in Path(".").glob("*.json")
        if file.name != "package.json" and file.name != "package-lock.json"
    )


def page_version() -> str:
    """Changes whenever a file of the web page does. It is part of the address of
    every script and stylesheet, and open pages reload themselves when it moves."""
    files = sorted(path for path in TEMPLATE_DIR.rglob("*") if path.suffix in (".html", ".js", ".css"))
    stamps = [f"{path.name} {path.stat().st_mtime_ns}" for path in files]
    return hashlib.sha256("\n".join(stamps).encode()).hexdigest()[:12]


def _find_static_path(url_path: str) -> Optional[Path]:
    """Return a file inside templates/static, never anything outside it."""
    static_root = (TEMPLATE_DIR / "static").resolve()
    try:
        path = (TEMPLATE_DIR / unquote(url_path).lstrip("/")).resolve()
    except (OSError, ValueError):
        return None
    return path if path.is_relative_to(static_root) and path.is_file() else None


def _find_media_path(filename: str) -> Optional[Path]:
    """Return a local film or subtitle file for its exact name, without any folder."""
    if is_subtitle_name(filename):
        for folder in _subtitle_folders():
            path = Path(folder) / filename
            if path.is_file():
                return path
        return None
    if not is_film_name(filename):
        return None

    for item in video_manager.list_videos():
        if item.get("name") != filename:
            continue
        path = Path(item.get("path", ""))
        if path.is_file():
            return path

    # The media inventory is refreshed asynchronously.  A freshly converted
    # file must nevertheless be downloadable immediately by its target Pi.
    find_video_file = getattr(video_manager, "find_video_file", None)
    if not callable(find_video_file):
        return None
    direct_path = find_video_file(filename)
    path = Path(direct_path) if direct_path else None
    if path and path.is_file() and path.name == filename:
        return path
    return None


def _thumbnail_cache_path(source: Path, size: str = "card") -> Path:
    stat = source.stat()
    key = hashlib.sha256(
        f"{source.resolve()}|{stat.st_mtime_ns}|{stat.st_size}".encode()
    ).hexdigest()[:24]
    suffix = "" if size == "card" else f"-{size}"
    return THUMBNAIL_DIR / f"{key}{suffix}.jpg"


def _generate_thumbnail(source: Path, target: Path, size: str = "card") -> bool:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}-{uuid.uuid4().hex}.jpg")
    video_filter = THUMBNAIL_FILTERS[size]

    for seek in ("1", "0"):
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-ss", seek, "-i", str(source),
                    "-frames:v", "1", "-vf", video_filter, "-q:v", "4",
                    str(tmp),
                ],
                capture_output=True,
                timeout=25,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            break

        if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(target)
            return True
        try:
            tmp.unlink()
        except OSError:
            pass

    return False


def get_thumbnail_path(filename: str, size: str = "card") -> Optional[Path]:
    if size not in THUMBNAIL_FILTERS or not is_film_name(filename):
        return None
    source = _find_media_path(filename)
    if not source:
        return None

    try:
        target = _thumbnail_cache_path(source, size)
    except OSError:
        return None
    if target.is_file() and target.stat().st_size > 0:
        return target

    with _thumbnail_lock:
        if target.is_file() and target.stat().st_size > 0:
            return target
        if _generate_thumbnail(source, target, size):
            return target
    return None


def _get_target_codec(pi_model: str) -> str:
    if "Raspberry Pi 4" in pi_model:
        return "h264"
    return "hevc"


def _get_conversion_job(device_id: str) -> Optional[ConversionJob]:
    with _conversion_jobs_lock:
        return _conversion_jobs.get(device_id)


def _set_conversion_job(job: ConversionJob) -> None:
    with _conversion_jobs_lock:
        _conversion_jobs[job.device_id] = job


def _conversion_job_payload(device_id: str) -> Optional[Dict[str, Any]]:
    """Return active conversion state for UI recovery after a page reload."""
    job = _get_conversion_job(device_id)
    if not job or job.status not in {"queued", "converting", "uploading"}:
        return None
    return {
        "status": job.status,
        "convert_progress": job.convert_progress,
        "upload_progress": job.upload_progress,
        "output_filename": job.output_filename,
        "source_filename": job.source_filename,
        "target_codec": job.target_codec,
    }


def _run_conversion(source_path: Path, output_path: Path, target_codec: str, device_id: str) -> bool:
    """Run ffmpeg conversion with progress tracking. Returns True on success."""
    job = _get_conversion_job(device_id)
    if not job:
        return False

    fps = 30.0
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "0", "-of", "csv=p=0", "-select_streams", "v:0",
             "-show_entries", "stream=avg_frame_rate", str(source_path)],
            capture_output=True, text=True, timeout=10,
        )
        if probe.returncode == 0 and probe.stdout.strip():
            match = re.match(r"(\d+)/(\d+)", probe.stdout.strip())
            if match:
                fps = float(match.group(1)) / float(match.group(2))
    except Exception:
        pass

    keyint = max(int(round(fps)), 1)
    log_info(f"Convert: detected fps={fps:.2f}, keyint={keyint} for {device_id}", component="remote")

    if target_codec == "h264":
        cmd = [
            "ffmpeg", "-y",
            "-i", str(source_path),
            "-an",
            "-vf", f"scale=-2:1080,fps={fps:.2f},format=yuv420p",
            "-c:v", "libx264",
            "-profile:v", "high",
            "-level", "4.1",
            "-preset", "medium",
            "-x264-params", f"keyint={keyint}:min-keyint={keyint}:scenecut=0:ref=3:bframes=2",
            "-b:v", "40M", "-maxrate", "50M", "-bufsize", "80M",
            "-progress", "pipe:1",
            "-nostats",
            str(output_path),
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(source_path),
            "-an",
            "-vf", f"scale=-2:1080,fps={fps:.2f},format=yuv420p",
            "-c:v", "libx265",
            "-preset", "medium",
            "-tag:v", "hvc1",
            "-x265-params", f"keyint={keyint}:min-keyint={keyint}:scenecut=0",
            "-b:v", "50M", "-maxrate", "60M", "-bufsize", "100M",
            "-progress", "pipe:1",
            "-nostats",
            str(output_path),
        ]

    # Get source duration for progress calculation
    duration = 0.0
    try:
        dur_probe = subprocess.run(
            ["ffprobe", "-v", "0", "-of", "csv=p=0", "-select_streams", "v:0",
             "-show_entries", "format=duration", str(source_path)],
            capture_output=True, text=True, timeout=10,
        )
        if dur_probe.returncode == 0 and dur_probe.stdout.strip():
            duration = float(dur_probe.stdout.strip())
    except Exception:
        pass

    if duration <= 0:
        duration = 30.0  # fallback

    log_info(f"Convert: starting ffmpeg for {device_id} ({target_codec}), duration={duration:.1f}s", component="remote")

    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_usec="):
                try:
                    usec = int(line.split("=")[1])
                    pct = min(usec / 1_000_000 / duration * 100, 99.9)
                    job.convert_progress = round(pct, 1)
                    _set_conversion_job(job)
                except (ValueError, ZeroDivisionError):
                    pass

        proc.wait(timeout=3600)

        if proc.returncode != 0:
            stderr = proc.stderr.read()[:500] if proc.stderr else ""
            job.status = "error"
            job.error = f"ffmpeg failed (code {proc.returncode}): {stderr}"
            _set_conversion_job(job)
            log_warning(f"Convert: ffmpeg error for {device_id}: {job.error}", component="remote")
            return False

        job.convert_progress = 100.0
        _set_conversion_job(job)
        log_info(f"Convert: completed for {device_id} -> {output_path.name}", component="remote")
        return True

    except subprocess.TimeoutExpired:
        job.status = "error"
        job.error = "ffmpeg timed out after 1 hour"
        _set_conversion_job(job)
        return False
    except FileNotFoundError:
        job.status = "error"
        job.error = "ffmpeg not found on this system"
        _set_conversion_job(job)
        return False
    except Exception as e:
        job.status = "error"
        job.error = f"Conversion failed: {e}"
        _set_conversion_job(job)
        return False


def update_runtime_from_config() -> None:
    enable_system_logging(config.enable_system_logging or config.debug_mode)
    
    available = list_available_videos()
    configured_basename = os.path.basename(config.video_file) if config.video_file else ""
    
    # Priority 1: Configured file
    if configured_basename in available:
        cluster_state.current_video = configured_basename
    # Priority 2: sync_test.mp4
    elif "sync_test.mp4" in available:
        cluster_state.current_video = "sync_test.mp4"
    # Priority 3: First available
    elif available:
        cluster_state.current_video = available[0]
        log_info(f"Configured video '{configured_basename}' not found. Falling back to '{available[0]}'", component="remote")
    else:
        log_warning("No media found in 'media/' directory.", component="remote")


def build_config_snapshot(device_id: str, role: str, manager: ConfigManager) -> Dict[str, Any]:
    # We use a hash or just the values to detect real changes if we want to be fancy,
    # but for now, we just ensure we don't clobber 'updated_at' on every poll.
    return {
        "device_id": device_id,
        "role": role,
        "config_path": manager.get_config_path() or f"{role}_config.ini",
        "fields": manager.get_editable_fields(role),
        "values": manager.get_editable_values(role),
        "updated_at": time.time(),
    }


def without_secrets(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of a config snapshot that is safe to send to a browser."""
    if "values" not in snapshot:
        return snapshot
    values = {
        key: SECRET_MASK if key in SECRET_KEYS and value else value
        for key, value in snapshot["values"].items()
    }
    return {**snapshot, "values": values}


def refresh_local_snapshot() -> Dict[str, Any]:
    # Only rebuild if not exists or explicitly needed
    if LOCAL_LEADER_ID not in config_snapshots:
        config_snapshots[LOCAL_LEADER_ID] = build_config_snapshot(LOCAL_LEADER_ID, "leader", config)
    return config_snapshots[LOCAL_LEADER_ID]


def store_config_message(payload: Dict[str, Any]) -> None:
    device_id = payload.get("device_id")
    if not device_id:
        return

    log_info(f"Config: received config_state from {device_id}", component="remote")

    # Update snapshot values but keep track of when they actually arrived
    existing_snapshot = config_snapshots.get(device_id, {})
    config_snapshots[device_id] = {**existing_snapshot, **payload, "updated_at": time.time()}
    config_messages[device_id] = {
        "status": payload.get("status", "ok"),
        "error": payload.get("error"),
        "requires_restart": payload.get("requires_restart", False),
        "updated_at": time.time(),
    }


def _handle_download_progress(msg: Dict[str, Any]) -> None:
    """Handle a real transfer-progress beacon sent by a collaborator while it
    downloads a file from the leader (see collaborator.py download_task)."""
    device_id = msg.get("device_id")
    if not device_id:
        return
    status = msg.get("status", "downloading")
    filename = msg.get("filename", "")
    if is_subtitle_name(filename):
        return  # tiny, and it must not stand in for the video that is being sent

    conv_job = _get_conversion_job(device_id)
    conv_active = conv_job is not None and conv_job.status == "uploading"

    if status == "error":
        error = msg.get("error", "Transfer to device failed")
        _set_transfer_job(TransferJob(device_id=device_id, filename=filename, status="error", error=error))
        if conv_active:
            conv_job.status = "error"
            conv_job.error = error
            _set_conversion_job(conv_job)
        return

    if status == "complete":
        _set_transfer_job(TransferJob(device_id=device_id, filename=filename, status="complete", percent=100.0))
        if conv_active:
            conv_job.status = "complete"
            conv_job.upload_progress = 100.0
            _set_conversion_job(conv_job)

        def _expire():
            time.sleep(8)
            job = _get_transfer_job(device_id)
            if job and job.status == "complete" and job.filename == filename:
                _clear_transfer_job(device_id)

        threading.Thread(target=_expire, daemon=True).start()
        return

    # in-progress beacon
    _set_transfer_job(TransferJob(
        device_id=device_id, filename=filename, status="transferring",
        percent=msg.get("percent", 0.0), bytes_done=msg.get("bytes", 0),
        total_bytes=msg.get("total", 0),
    ))
    if conv_active:
        conv_job.upload_progress = msg.get("percent", conv_job.upload_progress)
        _set_conversion_job(conv_job)


def _watch_transfer_fallback(device_id: str, filename: str, started_at: float) -> None:
    """Older collaborators (pre transfer-progress support) never send a
    download_progress beacon. If none shows up at all, fall back to the old
    optimistic "assume it worked" behavior rather than sitting at 0% forever.
    If beacons DO show up but then stop mid-transfer (dropped connection),
    time the job out as an error instead of hanging indefinitely."""
    time.sleep(8)
    job = _get_transfer_job(device_id)
    if job is None or job.filename != filename:
        return
    if job.updated_at <= started_at + 0.5 and job.status == "transferring" and job.percent == 0.0 and job.bytes_done == 0:
        # No beacon ever arrived - assume the target doesn't support reporting.
        _set_transfer_job(TransferJob(device_id=device_id, filename=filename, status="complete", percent=100.0))
        conv_job = _get_conversion_job(device_id)
        if conv_job and conv_job.status == "uploading":
            conv_job.status = "complete"
            conv_job.upload_progress = 100.0
            _set_conversion_job(conv_job)

        def _expire():
            time.sleep(8)
            j = _get_transfer_job(device_id)
            if j and j.status == "complete" and j.filename == filename:
                _clear_transfer_job(device_id)

        threading.Thread(target=_expire, daemon=True).start()
        return

    while True:
        time.sleep(5)
        job = _get_transfer_job(device_id)
        if job is None or job.filename != filename or job.status != "transferring":
            return
        if time.time() - job.updated_at > TRANSFER_PROGRESS_TIMEOUT:
            _set_transfer_job(TransferJob(
                device_id=device_id, filename=filename, status="error",
                error="Transfer stalled - no progress from device",
            ))
            conv_job = _get_conversion_job(device_id)
            if conv_job and conv_job.status == "uploading":
                conv_job.status = "error"
                conv_job.error = "Transfer stalled - no progress from device"
                _set_conversion_job(conv_job)
            return


# Leaders report about every 10 s. Three missed reports: stop guessing.
POSITION_TRUST_SECONDS = 35


def film_position(info: Dict[str, Any]) -> Optional[float]:
    """Seconds into the film right now, counted on from a leader's last report.
    None when it is stopped, silent, or runs a version that does not say."""
    position = info.get("position")
    if not info.get("is_playing") or not isinstance(position, (int, float)):
        return None
    elapsed = time.time() - info.get("position_at", 0)
    if elapsed > POSITION_TRUST_SECONDS:
        return None
    duration = info.get("duration")
    position += elapsed
    return position % duration if duration else position


def display_positions(info: Dict[str, Any]) -> Dict[str, float]:
    """Seconds into the film of every further display, counted on like
    film_position(), except that their lengths are not known here."""
    elapsed = time.time() - info.get("position_at", 0)
    reported = info.get("display_positions")
    if not info.get("is_playing") or not isinstance(reported, dict) or elapsed > POSITION_TRUST_SECONDS:
        return {}
    return {name: at + elapsed for name, at in reported.items() if isinstance(at, (int, float))}


def build_ui_state() -> Dict[str, Any]:
    refresh_local_snapshot()
    settle_renames()
    collaborators = command_manager.get_collaborators()
    avg_rtt = command_manager.get_average_rtt()
    compensation = compute_latency_compensation(
        avg_rtt,
        config.enable_latency_compensation,
        config.latency_factor,
    )

    if not cluster_state.is_playing:
        current_status = "Stopped"
    elif not cluster_state.is_master:
        current_status = "Syncing"
    else:
        current_status = "Leading"

    leader_video = cluster_state.current_video
    leader_optimized = False
    if leader_video:
        leader_video_path = video_manager.find_video_file(leader_video)
        if leader_video_path:
            meta = video_manager.get_metadata(leader_video_path)
            leader_optimized = meta.get("is_optimized", False)

    local_config = config_snapshots.get(LOCAL_LEADER_ID, {})
    devices = [
        {
            "device_id": LOCAL_LEADER_ID,
            "label": "This computer",
            "role": config.role_name(),
            "ip": "localhost",
            "status": "leading" if cluster_state.is_master else "ready",
            "online": True,
            "latency_ms": round(avg_rtt * 1000, 1) if avg_rtt > 0 else None,
            "config": without_secrets(local_config),
            "message": config_messages.get(LOCAL_LEADER_ID),
            "media": media_snapshots.get(LOCAL_LEADER_ID, []),
            "video_file": leader_video,
            "video_driver": local_config.get("video_driver", config.video_driver),
            "is_optimized": leader_optimized,
            "pi_model": "",
        }
    ]

    # Prune stale config snapshots/messages for device IDs no longer in the
    # live collaborators list (handles device renames gracefully).
    now = time.time()
    for device_id in list(config_snapshots.keys()):
        if device_id != LOCAL_LEADER_ID and device_id not in collaborators:
            if now - config_snapshots[device_id].get("updated_at", 0) > 300:
                del config_snapshots[device_id]
    for device_id in list(config_messages.keys()):
        if device_id != LOCAL_LEADER_ID and device_id not in collaborators:
            if now - config_messages[device_id].get("updated_at", 0) > 300:
                del config_messages[device_id]

    known_collaborator_ids = set(collaborators)
    known_collaborator_ids.update(
        device_id
        for device_id, snapshot in config_snapshots.items()
        if device_id != LOCAL_LEADER_ID and snapshot.get("role") == "collaborator"
    )
    known_collaborator_ids.update(
        device_id for device_id in config_messages if device_id != LOCAL_LEADER_ID
    )

    for device_id in sorted(known_collaborator_ids):
        info = collaborators.get(device_id, {})
        snapshot = config_snapshots.get(device_id, {})
        transfer_job = _get_transfer_job(device_id)
        devices.append(
            {
                "transfer_job": {
                    "filename": transfer_job.filename,
                    "status": transfer_job.status,
                    "percent": transfer_job.percent,
                    "bytes": transfer_job.bytes_done,
                    "total": transfer_job.total_bytes,
                    "error": transfer_job.error,
                } if transfer_job else None,
                "conversion_job": _conversion_job_payload(device_id),
                "device_id": device_id,
                "label": device_id,
                "role": snapshot.get("role")
                or ("leader" if info.get("status") == "leader" else "collaborator"),
                "ip": info.get("ip", "unknown"),
                "status": info.get("status", "unknown"),
                "online": info.get("online", False),
                "last_seen": info.get("last_seen"),
                "video_file": info.get("video_file", ""),
                "video_driver": info.get("video_driver", snapshot.get("video_driver", "")),
                "is_optimized": info.get("is_optimized", False),
                # None: this device runs a version that does not say.
                "is_playing": info.get("is_playing"),
                "position": film_position(info),
                "display_positions": display_positions(info),
                "duration": info.get("duration"),
                "hard_seeks": info.get("hard_seeks", 0),
                "sync_deviation": info.get("sync_deviation", 0.0),
                "playback_rate": info.get("playback_rate", 1.0),
                "latency_ms": round(command_manager.get_device_average_rtt(device_id) * 1000, 1)
                if command_manager.get_device_average_rtt(device_id) > 0
                else None,
                "config": without_secrets(snapshot) if snapshot else None,
                "message": config_messages.get(device_id),
                "media": media_snapshots.get(device_id),
                "pi_model": info.get("pi_model", ""),
                # None: an older version, or a computer whose displays are not
                # for kSync to arrange.
                "displays": info.get("displays"),
            }
        )

    return {
        "video_pos": max(0.0, cluster_state.video_pos - getattr(config, "emulated_render_lag", 0.05)),
        "duration": cluster_state.duration,
        "status": current_status,
        "is_playing": cluster_state.is_playing,
        "is_master": cluster_state.is_master,
        "current_video": cluster_state.current_video,
        "latency": {
            "enabled": config.enable_latency_compensation,
            "avg_rtt_ms": round(avg_rtt * 1000, 1) if avg_rtt > 0 else None,
            "compensation_ms": round(compensation * 1000, 1),
        },
        "available_videos": list_available_videos(),
        "available_schedules": list_available_schedules(),
        "page_version": page_version(),
        "devices": devices,
        "leader_media": video_manager.list_videos(),
        "subtitle_files": list_subtitle_files(),
        "transcribe_jobs": transcribe_jobs_now(),
        "fetch_jobs": fetch_jobs_now(),
        "renamed": {old: new for old, (new, _when) in list(recent_renames.items())},
    }


class RemoteHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        if config.debug_mode or config.enable_system_logging:
            super().log_message(format, *args)

    def _send_json(self, payload: Dict[str, Any], status: int = 200, cookie: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-type", "application/json")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def _send_file_range(self, file_path: Path) -> None:
        file_size = file_path.stat().st_size
        range_header = self.headers.get("Range")

        try:
            byte_range = resolve_byte_range(range_header, file_size)
        except ValueError:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            return

        start = 0
        end = file_size - 1
        status = 200
        if byte_range is not None:
            start, end = byte_range
            status = 206

        # Dynamic MIME type
        mime_type = "video/mp4"
        ext = file_path.suffix.lower()
        if ext == ".mov":
            mime_type = "video/quicktime"
        elif ext == ".mkv":
            mime_type = "video/x-matroska"
        elif ext == ".webm":
            mime_type = "video/webm"

        self.send_response(status)
        self.send_header("Content-type", mime_type)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.end_headers()

        with open(file_path, "rb") as file_handle:
            file_handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = file_handle.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _read_json_body(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_JSON_BYTES:
                return {}
            payload = json.loads(self.rfile.read(length).decode())
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def _answer_from_leader(self, answer: Optional[Dict[str, Any]]) -> None:
        if answer is None:
            self._send_json({"status": "error", "message": "The screen did not answer. It may still be starting."}, status=504)
        else:
            self._send_json(answer, status=200 if answer.get("status") == "ok" else 422)

    # ---------- Login ----------

    def _is_logged_in(self) -> bool:
        if is_this_computer(self.client_address[0], self.headers):
            return True
        for cookie in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = cookie.strip().partition("=")
            if name == SESSION_COOKIE:
                return login.is_session(value)
        return False

    def _may_enter(self) -> bool:
        """The only door: every request passes here before any route is looked
        at. Returns False if the request was refused and has been answered."""
        path = urlparse(self.path).path
        if self.command != "GET" and is_from_another_site(self.headers):
            self._send_json({"status": "error", "message": "This request came from another website"}, status=403)
            return False
        if self._is_logged_in():
            return True
        if self.command == "GET":
            if path.startswith("/static/"):
                return True
            if path in LINKED_PATHS and login.is_link(self.path):
                return True
            if path in ("/", "/classic"):
                self._send_page("login.html", status=401)
                return False
        if self.command == "PUT" and path in LINKED_PATHS and login.is_link(self.path):
            return True
        if self.command == "POST" and path == "/api/login":
            return True
        self._send_json({"status": "error", "message": "Log in first"}, status=401)
        return False

    def _send_page(self, template_name: str, status: int = 200) -> None:
        page = (TEMPLATE_DIR / template_name).read_text(encoding="utf-8")
        page = page.replace("{{password}}", "set" if login.has_password else "unset")
        page = page.replace("{{version}}", page_version())
        self.send_response(status)
        self.send_header("Content-type", "text/html; charset=utf-8")
        # The same address shows the login or the page.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page.encode("utf-8"))

    def _session_cookie(self) -> str:
        return f"{SESSION_COOKIE}={login.new_session()}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Lax"

    def _knows_password(self, password: object) -> bool:
        """Check a password. If it is wrong, the request has been answered."""
        try:
            if login.check(password, self.client_address[0]):
                return True
        except TooManyTries:
            self._send_json(
                {"status": "error", "message": f"Too many tries. Wait {WAIT_SECONDS} seconds, then try again."},
                status=429,
            )
            return False
        log_warning(f"Wrong web UI password from {self.client_address[0]}", component="remote")
        self._send_json({"status": "error", "message": "That is not the password"}, status=403)
        return False

    def _handle_login(self, payload: Dict[str, Any]) -> None:
        if self._knows_password(payload.get("password")):
            self._send_json({"status": "ok"}, cookie=self._session_cookie())

    def _handle_new_password(self, payload: Dict[str, Any]) -> None:
        # On this computer a forgotten password can simply be replaced.
        local = is_this_computer(self.client_address[0], self.headers)
        if not local and not self._knows_password(payload.get("current")):
            return
        try:
            login.set_password(payload.get("password"))
        except (ValueError, OSError) as exc:
            self._send_json({"status": "error", "message": str(exc)}, status=400)
            return
        log_info("Web UI password changed", component="remote")
        self._send_json({"status": "ok"}, cookie=self._session_cookie())

    def _handle_upload(self):
        """Handle multipart/form-data upload"""
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._send_json({"status": "error", "message": "Expected multipart/form-data"}, status=400)
            return

        boundary = content_type.split("boundary=")[1].encode()
        length = int(self.headers.get("Content-Length"))
        
        input_data = self.rfile.read(length)
        parts = input_data.split(b"--" + boundary)
        
        file_data = None
        filename = None
        
        for part in parts:
            if b"Content-Disposition" in part and b"filename=" in part:
                headers, body = part.split(b"\r\n\r\n", 1)
                if body.endswith(b"\r\n"):
                    body = body[:-2]
                
                file_data = body
                
                for line in headers.decode().split("\r\n"):
                    if "Content-Disposition" in line and "filename=" in line:
                        filename = line.split("filename=")[1].strip('"')
                        break
        
        if filename and is_subtitle_name(filename):
            self._save_subtitle_upload(filename, file_data)
            return

        if filename and not is_film_name(filename):
            self._send_json({"status": "error", "message": "kSync cannot play this kind of file"}, status=400)
            return

        if filename and file_data:
            target_dir = video_manager.get_primary_video_dir()
            target_path = os.path.join(target_dir, filename)
            
            with open(target_path, "wb") as f:
                f.write(file_data)
            
            log_info(f"Uploaded file saved to: {target_path}", "remote")
            video_manager.trigger_background_scan(force=True)
            
            # If a target device was specified, trigger a sync/download to that device
            parsed_path = urlparse(self.path)
            query = parse_qs(parsed_path.query)
            target_device_id = query.get("target_device_id", [None])[0]
            
            if target_device_id and target_device_id != LOCAL_LEADER_ID:
                log_info(f"Triggering automatic sync for {filename} to {target_device_id}", "remote")

                _set_transfer_job(TransferJob(device_id=target_device_id, filename=filename, status="transferring"))
                started_at = time.time()

                command_manager.send_command(
                    {
                        "type": "file_upload_notify",
                        "filename": filename,
                        "source_url": _link_for_device(target_device_id, "/api/media/download", filename=filename),
                        "target_device_id": target_device_id
                    },
                    target_pi=target_device_id
                )

                threading.Thread(
                    target=_watch_transfer_fallback, args=(target_device_id, filename, started_at), daemon=True
                ).start()

            self._send_json({"status": "ok", "filename": filename})
        else:
            self._send_json({"status": "error", "message": "No file found in request"}, status=400)

    def _save_subtitle_upload(self, filename: str, data: Optional[bytes]) -> None:
        """A subtitle file added by hand: kept beside the videos, sent to every screen."""
        if not data:
            self._send_json({"status": "error", "message": "That file is empty."}, status=400)
            return
        if len(data) > MAX_SUBTITLE_BYTES:
            self._send_json({"status": "error", "message": "That subtitle file is too big."}, status=413)
            return
        target = Path(video_manager.get_primary_video_dir()) / filename
        try:
            target.write_bytes(data)
        except OSError as exc:
            log_warning(f"Could not save {filename}: {exc}", component="remote")
            self._send_json({"status": "error", "message": "This computer could not save the file."}, status=500)
            return
        log_info(f"Subtitle file saved to: {target}", "remote")
        send_subtitles_to_screens([filename])
        self._send_json({"status": "ok", "filename": filename})

    def _handle_convert_and_upload(self):
        """Handle multipart upload with on-the-fly codec conversion for target device."""
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._send_json({"status": "error", "message": "Expected multipart/form-data"}, status=400)
            return

        parsed_path = urlparse(self.path)
        query = parse_qs(parsed_path.query)
        target_device_id = query.get("target_device_id", [None])[0]
        if not target_device_id:
            self._send_json({"status": "error", "message": "target_device_id required"}, status=400)
            return

        # Check for existing job
        existing = _get_conversion_job(target_device_id)
        if existing and existing.status in ("queued", "converting", "uploading"):
            self._send_json({"status": "error", "message": "A conversion is already in progress for this device"}, status=409)
            return

        # Get device info and determine target codec
        collaborators = command_manager.get_collaborators()
        device_info = collaborators.get(target_device_id, {})
        pi_model = device_info.get("pi_model", "")
        target_codec = _get_target_codec(pi_model)
        log_info(f"Convert: target={target_device_id} pi_model='{pi_model}' codec={target_codec}", component="remote")

        # Parse the uploaded file
        boundary = content_type.split("boundary=")[1].encode()
        length = int(self.headers.get("Content-Length"))
        input_data = self.rfile.read(length)
        parts = input_data.split(b"--" + boundary)

        file_data = None
        source_filename = None
        for part in parts:
            if b"Content-Disposition" in part and b"filename=" in part:
                headers, body = part.split(b"\r\n\r\n", 1)
                if body.endswith(b"\r\n"):
                    body = body[:-2]
                file_data = body
                for line in headers.decode().split("\r\n"):
                    if "Content-Disposition" in line and "filename=" in line:
                        source_filename = line.split("filename=")[1].strip('"')
                        break

        if not source_filename or not file_data:
            self._send_json({"status": "error", "message": "No file found in request"}, status=400)
            return

        # Save source file temporarily
        CONVERT_TMP.mkdir(parents=True, exist_ok=True)
        source_stem = Path(source_filename).stem
        safe_stem = re.sub(r'[^a-zA-Z0-9_-]', '_', source_stem)
        source_path = CONVERT_TMP / f"{uuid.uuid4().hex}_{safe_stem}{Path(source_filename).suffix}"
        with open(source_path, "wb") as f:
            f.write(file_data)

        # Determine output filename
        codec_tag = f"pi5_hevc" if target_codec == "hevc" else "pi4_h264"
        output_filename = f"{safe_stem}_{codec_tag}.mp4"
        output_path = Path("media") / output_filename

        # Create job record
        job = ConversionJob(
            device_id=target_device_id,
            status="converting",
            source_filename=source_filename,
            output_filename=output_filename,
            target_codec=target_codec,
        )
        _set_conversion_job(job)

        # Run conversion in background
        def _do_conversion():
            job = _get_conversion_job(target_device_id)
            if not job:
                return

            try:
                success = _run_conversion(source_path, output_path, target_codec, target_device_id)
                if not success:
                    return

                # Keep UI inventory current, but do not make the transfer
                # depend on this asynchronous scan (the download endpoint
                # resolves the new file directly as well).
                video_manager.trigger_background_scan(force=True)

                # Conversion done, trigger upload to target device
                job.status = "uploading"
                _set_conversion_job(job)
                _set_transfer_job(TransferJob(device_id=target_device_id, filename=output_filename, status="transferring"))
                transfer_started_at = time.time()

                # Trigger file sync to the target device
                command_manager.send_command(
                    {
                        "type": "file_upload_notify",
                        "filename": output_filename,
                        "source_url": _link_for_device(target_device_id, "/api/media/download", filename=output_filename),
                        "target_device_id": target_device_id,
                    },
                    target_pi=target_device_id,
                )

                # Actual completion is now driven by "download_progress" beacons
                # from the target device (see _handle_download_progress), with
                # _watch_transfer_fallback covering devices too old to send them.
                threading.Thread(
                    target=_watch_transfer_fallback,
                    args=(target_device_id, output_filename, transfer_started_at),
                    daemon=True,
                ).start()
                log_info(f"Convert+Upload: transfer to {target_device_id} started for {output_filename}", component="remote")

            except Exception as e:
                job.status = "error"
                job.error = str(e)
                _set_conversion_job(job)
                log_warning(f"Convert+Upload: failed for {target_device_id}: {e}", component="remote")
            finally:
                # Clean up source temp file
                try:
                    if source_path.exists():
                        source_path.unlink()
                except Exception:
                    pass

        threading.Thread(target=_do_conversion, daemon=True).start()

        self._send_json({
            "status": "started",
            "job": {
                "device_id": target_device_id,
                "output_filename": output_filename,
                "target_codec": target_codec,
            },
        })

    def do_GET(self):
        if self._may_enter():
            self._get()

    def do_POST(self):
        if self._may_enter():
            self._post()

    def do_DELETE(self):
        if self._may_enter():
            self._delete()

    def do_PUT(self):
        if self._may_enter():
            self._put()

    def _put(self):
        parsed_path = urlparse(self.path)
        if parsed_path.path == "/api/media/receive":
            self._handle_receive(parse_qs(parsed_path.query).get("filename", [""])[0])
            return
        self.send_error(404)

    def _handle_receive(self, filename: str) -> None:
        """A screen sends a video this computer asked it for."""
        with fetch_lock:
            job = fetch_jobs.get(filename)
            allowed = (is_film_name(filename) or is_subtitle_name(filename)) and job is not None and job["status"] == "waiting"
            if allowed:
                job["status"] = "copying"
        if not allowed:
            self._send_json({"status": "error", "message": "Nothing is waiting for this video"}, status=403)
            return
        try:
            total = int(self.headers.get("Content-Length", ""))
        except ValueError:
            total = -1
        if total <= 0:
            self._finish_fetch(filename, "The screen did not say how big the video is.")
            self._send_json({"status": "error", "message": "Content-Length required"}, status=411)
            return
        with fetch_lock:
            job["total"] = total
        # A screen that loses its power mid-copy must not hold the job forever.
        self.connection.settimeout(FETCH_STALL_SECONDS)
        folder = Path(video_manager.get_primary_video_dir())
        part = folder / f".{filename}.part"
        error = ""
        try:
            remaining = total
            with open(part, "wb") as handle:
                while remaining > 0:
                    block = self.rfile.read(min(FETCH_CHUNK, remaining))
                    if not block:
                        break
                    handle.write(block)
                    remaining -= len(block)
                    with fetch_lock:
                        job["bytes"] += len(block)
            if remaining > 0:
                error = "The copy stopped before the end. Try again."
            else:
                os.replace(part, folder / filename)
        except socket.timeout:
            error = "The screen stopped sending. Try again."
        except OSError as exc:
            log_warning(f"Copy of {filename} failed: {exc}", component="remote")
            error = "This computer could not save the video. Its disk may be full."
        if error:
            try:
                part.unlink()
            except OSError:
                pass
        self._finish_fetch(filename, error)
        if error:
            self._send_json({"status": "error", "message": error}, status=500)
        else:
            video_manager.trigger_background_scan(force=True)
            self._send_json({"status": "ok"})

    def _finish_fetch(self, filename: str, error: str) -> None:
        with fetch_lock:
            job = fetch_jobs.get(filename)
            if job:
                job.update(status="error" if error else "done", error=error, finished=time.time())

    def _handle_fetch(self, payload: Dict[str, Any]) -> None:
        """Ask a screen to send this computer one of its videos."""
        device_id, filename = payload.get("device_id"), payload.get("filename")

        def refuse(message: str, status: int = 422) -> None:
            self._send_json({"status": "error", "message": message}, status=status)

        if not isinstance(device_id, str) or not device_id or device_id == LOCAL_LEADER_ID:
            refuse("Choose a screen to copy it from", 400)
            return
        if not is_film_name(filename):
            refuse("That is not the name of a video", 400)
            return
        if _find_media_path(filename):
            refuse("This computer already has it")
            return
        listed = next((item for item in media_snapshots.get(device_id) or [] if item.get("name") == filename), None)
        if listed is None:
            refuse(f"{device_id} does not have that video")
            return
        with fetch_lock:
            job = fetch_jobs.get(filename)
            if job and job["status"] in ("waiting", "copying"):
                refuse("It is already being copied")
                return
        size = int(listed.get("size") or 0)
        folder = video_manager.get_primary_video_dir()
        free = shutil.disk_usage(folder).free
        if free < size + FETCH_SPARE_BYTES:
            refuse(
                f"Not enough space on this computer: it needs {_megabytes(size)} "
                f"and has {_megabytes(free)} free."
            )
            return
        url = _link_for_device(device_id, "/api/media/receive", filename=filename)
        if not url:
            refuse("This computer cannot find its way to that screen")
            return
        with fetch_lock:
            fetch_jobs[filename] = {
                "device_id": device_id, "status": "waiting", "bytes": 0,
                "total": size, "error": "", "started": time.time(),
            }
        command_manager.send_command(
            {
                "type": "file_send_request",
                "filename": filename,
                "target_url": url,
                "target_device_id": device_id,
            },
            target_pi=device_id,
        )
        self._send_json({"status": "requested"}, status=202)

    def _get(self):
        parsed_path = urlparse(self.path)
        path = parsed_path.path

        if path in ("/", "/classic"):
            self._send_page("index.html" if path == "/" else "classic.html")
            return

        if path.startswith("/static/"):
            file_path = _find_static_path(path)
            if file_path:
                self.send_response(200)
                if file_path.suffix == ".css":
                    self.send_header("Content-type", "text/css")
                elif file_path.suffix == ".js":
                    self.send_header("Content-type", "application/javascript")
                elif file_path.suffix == ".woff2":
                    self.send_header("Content-type", "font/woff2")
                self.send_header("Cache-Control", "no-cache" if file_path.suffix != ".woff2" else "max-age=86400")
                self.end_headers()
                with open(file_path, "rb") as f:
                    self.wfile.write(f.read())
                return
            self.send_error(404)
            return

        if path == "/api/access":
            address = _own_address()
            self._send_json({
                "has_password": login.has_password,
                "this_computer": is_this_computer(self.client_address[0], self.headers),
                "address": f"http://{address}:8080" if address else None,
            })
            return

        if path in ["/state", "/json", "/api/state"]:
            self._send_json(build_ui_state())
            return

        if path == "/api/schedule/download":
            query = parse_qs(parsed_path.query)
            device_id = query.get("device_id", [None])[0]
            try:
                draft_path = _schedule_draft_path(device_id)
            except ValueError:
                self.send_error(400, "Invalid device ID")
                return
            if not draft_path.is_file():
                self.send_error(404, "Schedule draft not found")
                return
            try:
                payload = draft_path.read_bytes()
            except OSError:
                self.send_error(404, "Schedule draft not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
            return

        if path == "/api/media/download":
            query = parse_qs(parsed_path.query)
            filename = query.get("filename", [None])[0]
            if not filename:
                self.send_error(400, "filename required")
                return
            
            file_path = _find_media_path(filename)
            if not file_path:
                self.send_error(404, "File not found")
                return
                
            try:
                self._send_file_range(file_path)
            except Exception as exc:
                log_info(f"Download error: {exc}", component="remote")
            return

        if path == "/api/thumbnail":
            query = parse_qs(parsed_path.query)
            filename = query.get("filename", [None])[0]
            size = query.get("size", ["card"])[0]
            thumbnail = get_thumbnail_path(filename, size) if filename else None
            if not thumbnail:
                self.send_error(404, "Thumbnail not available")
                return

            try:
                data = thumbnail.read_bytes()
            except OSError:
                self.send_error(404, "Thumbnail not available")
                return

            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return

        if path.startswith("/video_file"):
            if not cluster_state.current_video:
                self.send_error(404, "No video selected")
                return
                
            video_path = _find_media_path(cluster_state.current_video)
            if not video_path:
                self.send_error(404, "Media file not found")
                return
            try:
                self._send_file_range(video_path)
            except (ConnectionResetError, BrokenPipeError):
                pass
            except Exception as exc:
                log_info(f"Stream error: {exc}", component="remote")
            return

        if path == "/api/media/convert-status":
            query = parse_qs(parsed_path.query)
            device_id = query.get("device_id", [None])[0]
            if not device_id:
                self._send_json({"status": "error", "message": "device_id required"}, status=400)
                return
            job = _get_conversion_job(device_id)
            if not job:
                self._send_json({"status": "not_found"})
                return
            self._send_json({
                "status": job.status,
                "convert_progress": job.convert_progress,
                "upload_progress": job.upload_progress,
                "output_filename": job.output_filename,
                "source_filename": job.source_filename,
                "target_codec": job.target_codec,
                "error": job.error,
            })
            return

        if path == "/api/logs":
            query = parse_qs(parsed_path.query)
            device_id = query.get("device_id", [None])[0]
            if not device_id:
                self._send_json({"status": "error", "message": "device_id required"}, status=400)
                return

            if device_id == LOCAL_LEADER_ID:
                try:
                    log_paths = log_file_paths()
                    sys_log_path = log_paths.get("system", "logs/kitchensync.log")
                    if os.path.exists(sys_log_path):
                        with open(sys_log_path, "r", errors="replace") as f:
                            lines = f.readlines()
                            log_content = "".join(lines[-100:])
                            if len(log_content) > 30000:
                                log_content = "... [TRUNCATED] ...\n" + log_content[-30000:]
                    else:
                        log_content = "No log file found on leader."
                    self._send_json({"status": "ok", "logs": log_content})
                except Exception as exc:
                    self._send_json({"status": "error", "message": f"Failed to read leader logs: {exc}"}, status=500)
                return
            else:
                event = threading.Event()
                log_events[device_id] = event
                
                if device_id in log_snapshots:
                    del log_snapshots[device_id]
                
                command_manager.send_command(
                    {"type": "log_request", "target_device_id": device_id},
                    target_pi=device_id
                )
                
                event_set = event.wait(1.5)
                if event_set and device_id in log_snapshots:
                    self._send_json({"status": "ok", "logs": log_snapshots[device_id]})
                else:
                    cached_log = log_snapshots.get(device_id, "Timeout: No response from collaborator.")
                    self._send_json({"status": "ok", "logs": cached_log})
                
                if device_id in log_events:
                    del log_events[device_id]
                return

        self.send_error(404)

    def _delete(self):
        parsed_path = urlparse(self.path)
        action = parsed_path.path.strip("/")
        
        if action == "api/media":
            query = parse_qs(parsed_path.query)
            device_id = query.get("device_id", [None])[0]
            filename = query.get("filename", [None])[0]
            
            if not device_id or not filename:
                self._send_json({"status": "error", "message": "device_id and filename required"}, status=400)
                return
                
            if device_id == LOCAL_LEADER_ID:
                if video_manager.delete_video(filename):
                    self._send_json({"status": "ok"})
                else:
                    self._send_json({"status": "error", "message": "File not found"}, status=404)
                return
            
            command_manager.send_command(
                {"type": "file_delete_request", "filename": filename, "target_device_id": device_id},
                target_pi=device_id
            )
            self._send_json({"status": "requested"}, status=202)
            return

        self.send_error(404)

    def _post(self):
        parsed_path = urlparse(self.path)
        action = parsed_path.path.strip("/")
        query = parse_qs(parsed_path.query)
        
        if action == "api/media/upload":
            self._handle_upload()
            return

        if action == "api/media/convert-and-upload":
            self._handle_convert_and_upload()
            return

        if action == "api/discover":
            command_manager.send_command({"type": "discover", "device_id": LOCAL_LEADER_ID})
            log_info("Discover: manual scan requested from web UI", component="remote")
            self._send_json({"status": "requested"})
            return

        payload = self._read_json_body()

        if action == "api/login":
            self._handle_login(payload)
            return

        if action == "api/login/password":
            self._handle_new_password(payload)
            return

        if action == "api/logout":
            self._send_json({"status": "ok"}, cookie=f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            return

        if action == "api/schedule/request":
            device_id = payload.get("device_id") or _find_real_leader()
            if not device_id or device_id == LOCAL_LEADER_ID:
                self._send_json({"status": "error", "message": "A remote leader is required for schedule editing"}, status=400)
                return
            self._answer_from_leader(ask_leader(device_id, {"type": "schedule_request"}, "schedule_state", 1.5))
            return

        if action == "api/schedule/save":
            device_id = payload.get("device_id") or _find_real_leader()
            if not device_id or device_id == LOCAL_LEADER_ID:
                self._send_json({"status": "error", "message": "A remote leader is required for schedule editing"}, status=400)
                return
            try:
                layers, cues = validate_schedule(payload)
                draft_path = _schedule_draft_path(device_id)
                source_url = _link_for_device(device_id, "/api/schedule/download", device_id=device_id)
                if not source_url:
                    raise ScheduleError("The controller could not determine an address for the leader")
                draft_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = draft_path.with_name(f".{draft_path.name}.{uuid.uuid4().hex}.tmp")
                # The page sends layers only to a device that knows them.
                contents = {"layers": layers, "cues": cues} if "layers" in payload else cues
                temporary.write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")
                temporary.replace(draft_path)
            except (ScheduleError, ValueError, OSError) as exc:
                self._send_json({"status": "error", "message": str(exc)}, status=400)
                return
            command_manager.send_command(
                {
                    "type": "schedule_update",
                    "request_id": uuid.uuid4().hex,
                    "source_url": source_url,
                    "target_device_id": device_id,
                },
                target_pi=device_id,
            )
            self._send_json({"status": "requested", "message": "Draft sent to leader; it applies on next playback"}, status=202)
            return

        if action == "api/schedule/test":
            device_id = payload.get("device_id") or _find_real_leader()
            if not device_id or device_id == LOCAL_LEADER_ID:
                self._send_json({"status": "error", "message": "A remote leader is required to try a cue"}, status=400)
                return
            try:
                cue = validate_schedule_cues([payload.get("cue")])[0]
            except ScheduleError as exc:
                self._send_json({"status": "error", "message": str(exc)}, status=400)
                return
            command = {"type": "schedule_test", "request_id": uuid.uuid4().hex, "cue": cue}
            # A MIDI box needs two seconds to wake up.
            self._answer_from_leader(ask_leader(device_id, command, "schedule_test_result", 4.0))
            return

        if action in ("api/bulbs/find", "api/bulbs/blink"):
            device_id = payload.get("device_id") or _find_real_leader()
            if not device_id or device_id == LOCAL_LEADER_ID:
                self._send_json({"status": "error", "message": "A remote leader is required to find bulbs"}, status=400)
                return
            if action == "api/bulbs/find":
                command, answer, seconds = {"type": "find_bulbs"}, "bulbs_found", 4.0
            else:
                mac = str(payload.get("mac", "")).lower().replace(":", "").replace("-", "")
                if not re.fullmatch(r"[0-9a-f]{12}", mac):
                    self._send_json({"status": "error", "message": "A bulb is named by 12 hexadecimal characters"}, status=400)
                    return
                command, answer, seconds = {"type": "blink_bulb", "mac": mac}, "bulb_blinked", 5.0
            command["request_id"] = uuid.uuid4().hex
            self._answer_from_leader(ask_leader(device_id, command, answer, seconds))
            return

        if action == "api/media/fetch":
            self._handle_fetch(payload)
            return

        if action == "api/media/sync":
            device_id = payload.get("device_id")
            filename = payload.get("filename")
            if not device_id or not filename:
                self._send_json({"status": "error", "message": "device_id and filename required"}, status=400)
                return
            
            command_manager.send_command(
                {
                    "type": "file_upload_notify",
                    "filename": filename,
                    "source_url": _link_for_device(device_id, "/api/media/download", filename=filename),
                    "target_device_id": device_id
                },
                target_pi=device_id
            )
            # The subtitles go with the videos, so a screen is never without them.
            if device_id != LOCAL_LEADER_ID:
                send_subtitles_to_screens(device_ids=[device_id])
            self._send_json({"status": "requested"}, status=202)
            return

        if action == "api/subtitles/save":
            device_id = payload.get("device_id")
            updates = payload.get("updates")
            problem = check_subtitle_update(updates)
            if problem:
                self._send_json({"status": "error", "message": problem}, status=400)
                return
            if not isinstance(device_id, str) or not device_id or device_id == LOCAL_LEADER_ID:
                self._send_json({"status": "error", "message": "Choose a screen."}, status=400)
                return
            if device_id not in screens_with_subtitles():
                self._send_json({"status": "error", "message": "This screen is off, or runs a kSync without subtitles."}, status=422)
                return
            send_subtitle_update(device_id, updates)
            self._send_json({"status": "requested"}, status=202)
            return

        if action == "api/subtitles/all":
            if not isinstance(payload.get("on"), bool):
                self._send_json({"status": "error", "message": "Say on or off."}, status=400)
                return
            targets = screens_with_subtitles()
            for device_id in targets:
                send_subtitle_update(device_id, {"subtitles_on": payload["on"]})
            self._send_json({"status": "requested", "screens": targets}, status=202)
            return

        if action == "api/subtitles/transcribe":
            problem = start_transcription(payload.get("filename"))
            if problem:
                self._send_json({"status": "error", "message": problem}, status=409 if "being transcribed" in problem else 422)
                return
            self._send_json({"status": "started"}, status=202)
            return

        if action == "api/media/request":
            device_id = payload.get("device_id")
            if not device_id:
                self._send_json({"status": "error", "message": "device_id required"}, status=400)
                return
            
            if device_id == LOCAL_LEADER_ID:
                media_snapshots[LOCAL_LEADER_ID] = video_manager.list_videos()
                self._send_json({"status": "ok", "media": media_snapshots[LOCAL_LEADER_ID]})
                return
                
            command_manager.send_command(
                {"type": "file_list_request", "target_device_id": device_id},
                target_pi=device_id
            )
            self._send_json({"status": "requested"}, status=202)
            return

        if action in {"play", "api/play"}:
            # If there's a real Pi leader, delegate to it instead of broadcasting.
            real_leader = _find_real_leader()
            if real_leader:
                command_manager.send_command(
                    {"type": "remote_start"},
                    target_pi=real_leader,
                )
                log_info(f"Delegated play to leader {real_leader}", component="remote")
                self.send_response(204)
                self.end_headers()
                return

            cluster_state.is_playing = True
            cluster_state.is_master = True
            cluster_state.master_start_time = time.time()

            start_cmd = {
                "type": "start",
                "video_file": cluster_state.current_video,
                "start_time": cluster_state.master_start_time,
                "schedule": [],
                "debug_mode": config.debug_mode,
                "sync_params": {
                    "max_drift": config.max_drift,
                    "min_drift": config.min_drift,
                    "kp": config.kp,
                    "min_rate": config.min_rate,
                    "max_rate": config.max_rate,
                    "max_samples": config.max_samples,
                },
            }
            command_manager.send_command(start_cmd)
            log_info(f"Cluster PLAY: {cluster_state.current_video}", component="remote")
            self.send_response(204)
            self.end_headers()
            return

        if action in {"stop", "api/stop"}:
            real_leader = _find_real_leader()
            if real_leader:
                command_manager.send_command(
                    {"type": "remote_stop"},
                    target_pi=real_leader,
                )
                log_info(f"Delegated stop to leader {real_leader}", component="remote")
            else:
                command_manager.send_command({"type": "stop"})
            cluster_state.is_playing = False
            cluster_state.is_master = False
            log_info("Cluster STOP", component="remote")
            self.send_response(204)
            self.end_headers()
            return

        if action == "api/seeks/reset":
            for device_id, info in command_manager.collaborators.items():
                info["hard_seeks"] = 0
            command_manager.send_command({"type": "reset_seeks"})
            log_info("Cluster: Reset seeks command sent to all collaborators", component="remote")
            self.send_response(204)
            self.end_headers()
            return

        if action == "api/seek":
            new_pos = payload.get("value", 0)
            cluster_state.video_pos = float(new_pos)
            cluster_state.master_start_time = time.time() - cluster_state.video_pos
            
            command_manager.send_command({"type": "remote_seek", "value": cluster_state.video_pos})
            log_info(f"Cluster SEEK: {cluster_state.video_pos:.2f}s", component="remote")
            self.send_response(204)
            self.end_headers()
            return

        if action in {"set_video", "api/video"}:
            new_file = query.get("file", [None])[0]
            if new_file:
                cluster_state.current_video = new_file
                log_info(f"Video changed to: {new_file}", component="remote")
                if cluster_state.is_playing:
                    command_manager.send_command({"type": "stop"})
                    cluster_state.is_playing = False
                # Persist so the Configuration panel's video_file dropdown
                # reflects what's actually loaded, and a leader restart
                # resumes the same video (collaborators already persist
                # video_file on every Load; the leader previously didn't).
                config.clean_and_save_config("ksync_webui.ini", {"video_file": new_file}, role="leader")
                config_snapshots[LOCAL_LEADER_ID] = build_config_snapshot(LOCAL_LEADER_ID, "leader", config)
            self.send_response(204)
            self.end_headers()
            return

        if action == "api/config/request":
            device_id = payload.get("device_id")
            if not device_id:
                self._send_json({"status": "error", "error": "device_id is required"}, status=400)
                return

            if device_id == LOCAL_LEADER_ID:
                self._send_json({"status": "ok", "config": without_secrets(refresh_local_snapshot())})
                return

            command_manager.send_command(
                {"type": "config_request", "target_device_id": device_id},
                target_pi=device_id,
            )
            self._send_json({"status": "requested"}, status=202)
            return

        if action == "api/config/save":
            device_id = payload.get("device_id")
            updates = {
                key: value for key, value in payload.get("updates", {}).items()
                if not (key in SECRET_KEYS and value == SECRET_MASK)
            }
            if not device_id:
                self._send_json({"status": "error", "error": "device_id is required"}, status=400)
                return
            # Subtitle settings never ride along with others: that restarts the screen.
            if not set(updates) <= SUBTITLE_KEYS:
                updates = {key: value for key, value in updates.items() if key not in SUBTITLE_KEYS}

            own_name = config.device_id if device_id == LOCAL_LEADER_ID else device_id
            if "device_id" in updates and updates["device_id"] != own_name:
                problem = check_rename(own_name, updates["device_id"])
                if problem:
                    self._send_json({"status": "error", "error": problem}, status=400)
                    return

            if device_id == LOCAL_LEADER_ID:
                editable_keys = {
                    field["key"] for field in config.get_editable_fields("leader")
                }
                filtered_updates = {
                    key: value for key, value in updates.items() if key in editable_keys
                }
                config.clean_and_save_config("ksync_webui.ini", filtered_updates, role="leader")
                update_runtime_from_config()
                
                config_snapshots[LOCAL_LEADER_ID] = build_config_snapshot(LOCAL_LEADER_ID, "leader", config)
                
                config_messages[LOCAL_LEADER_ID] = {
                    "status": "ok",
                    "requires_restart": False,
                    "updated_at": time.time(),
                }
                self._send_json({"status": "ok"})
                return

            command_manager.send_command(
                {
                    "type": "config_update",
                    "target_device_id": device_id,
                    "updates": updates,
                },
                target_pi=device_id,
            )
            if "device_id" in updates and updates["device_id"] != device_id:
                request_rename(device_id, updates["device_id"])
            self._send_json({"status": "requested"}, status=202)
            return

        if action == "api/config/reset":
            device_id = payload.get("device_id")
            if not device_id:
                self._send_json({"status": "error", "error": "device_id is required"}, status=400)
                return

            if device_id == LOCAL_LEADER_ID:
                defaults = config.get_default_values("leader")
                config.clean_and_save_config("ksync_webui.ini", defaults, role="leader")
                update_runtime_from_config()
                config_snapshots[LOCAL_LEADER_ID] = build_config_snapshot(
                    LOCAL_LEADER_ID, "leader", config
                )
                config_messages[LOCAL_LEADER_ID] = {
                    "status": "ok",
                    "requires_restart": True,
                    "updated_at": time.time(),
                }
                self._send_json({"status": "ok"})
                return

            command_manager.send_command(
                {"type": "config_reset", "target_device_id": device_id},
                target_pi=device_id,
            )
            self._send_json({"status": "requested"}, status=202)
            return

        if action == "api/media/load":
            device_id = payload.get("device_id")
            filename = payload.get("filename")
            if not device_id or not filename:
                self._send_json({"status": "error", "message": "device_id and filename required"}, status=400)
                return

            if device_id == LOCAL_LEADER_ID:
                cluster_state.current_video = filename
                log_info(f"Video changed to: {filename}", component="remote")
                if cluster_state.is_playing:
                    command_manager.send_command({"type": "stop"})
                    cluster_state.is_playing = False
                config.clean_and_save_config("ksync_webui.ini", {"video_file": filename}, role="leader")
                config_snapshots[LOCAL_LEADER_ID] = build_config_snapshot(LOCAL_LEADER_ID, "leader", config)
                self._send_json({"status": "ok"})
                return

            # Persist as the device's configured video_file; the device saves
            # and restarts itself (leader restarts on video change, collaborator
            # restarts on any config update), then playback resumes with the
            # new file via the normal start-command flow.
            log_info(f"Load video '{filename}' on {device_id}", component="remote")
            command_manager.send_command(
                {
                    "type": "config_update",
                    "target_device_id": device_id,
                    "updates": {"video_file": filename},
                },
                target_pi=device_id,
            )
            self._send_json({"status": "requested"}, status=202)
            return

        if action == "api/device/update":
            device_id = payload.get("device_id")
            if not device_id:
                self._send_json({"status": "error", "message": "device_id required"}, status=400)
                return
            threading.Thread(target=_update_device, args=(device_id,), daemon=True).start()
            self._send_json({"status": "started", "message": "Update initiated"})
            return

        self.send_error(404)


class RobustRemoteServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        exctype, _value = sys.exc_info()[:2]
        if exctype in (ConnectionResetError, BrokenPipeError):
            return
        super().handle_error(request, client_address)


def _handle_leader_announce(msg: Dict[str, Any], addr: tuple) -> None:
    device_id = msg.get("device_id")
    if not device_id:
        return
    log_info(f"Discover: leader_announce from {device_id} at {addr[0]}", component="remote")
    command_manager.collaborators[device_id] = {
        "ip": addr[0],
        "last_seen": time.time(),
        "status": msg.get("status", "leader"),
        "video_file": msg.get("video_file", ""),
        "video_driver": msg.get("video_driver", ""),
        "is_optimized": msg.get("is_optimized", False),
        "is_playing": msg.get("is_playing"),
        "position": msg.get("position"),
        "position_at": time.time(),
        "display_positions": msg.get("display_positions"),
        "duration": msg.get("duration"),
        "hard_seeks": 0,
        "pi_model": msg.get("pi_model", ""),
        "displays": msg.get("displays"),
    }


def start_remote():
    """Start the remote controller services."""
    update_runtime_from_config()

    command_manager.register_handler("leader_announce", lambda msg, addr: _handle_leader_announce(msg, addr))
    command_manager.register_handler("config_state", lambda msg, addr: store_config_message(msg))
    command_manager.register_handler(
        "config_update_result", lambda msg, addr: store_config_message(msg)
    )
    
    def store_media_message(payload):
        device_id = payload.get("device_id")
        if device_id:
            media_snapshots[device_id] = payload.get("media", [])
            
    command_manager.register_handler("file_list_response", lambda msg, addr: store_media_message(msg))

    def store_log_message(payload):
        device_id = payload.get("device_id")
        if device_id:
            log_snapshots[device_id] = payload.get("logs", "")
            if device_id in log_events:
                log_events[device_id].set()

    command_manager.register_handler("log_response", lambda msg, addr: store_log_message(msg))

    def pass_on_answer(msg, addr):
        waiting = schedule_answers.get((msg.get("device_id"), msg["type"]))
        if waiting:
            waiting.put(msg)

    command_manager.register_handler("schedule_state", pass_on_answer)
    command_manager.register_handler("schedule_test_result", pass_on_answer)
    command_manager.register_handler("bulbs_found", pass_on_answer)
    command_manager.register_handler("bulb_blinked", pass_on_answer)
    command_manager.register_handler("download_progress", lambda msg, addr: _handle_download_progress(msg))

    sync_broadcaster.setup_socket()

    def master_clock():
        last_broadcast = 0.0
        last_send_error_at = 0.0
        while True:
            if cluster_state.is_master and cluster_state.is_playing:
                cluster_state.video_pos = time.time() - cluster_state.master_start_time
                compensation = 0.0

                if time.time() - last_broadcast > 2.0:
                    start_cmd = {
                        "type": "start",
                        "video_file": cluster_state.current_video,
                        "start_time": cluster_state.master_start_time,
                        "schedule": [],
                        "debug_mode": config.debug_mode,
                        "sync_params": {
                            "max_drift": config.max_drift,
                            "min_drift": config.min_drift,
                            "kp": config.kp,
                            "min_rate": config.min_rate,
                            "max_rate": config.max_rate,
                            "max_samples": config.max_samples,
                        },
                    }
                    command_manager.send_command(start_cmd)
                    last_broadcast = time.time()

                sync_packet = json.dumps(
                    {
                        "type": "sync",
                        "time": cluster_state.video_pos + compensation,
                        "leader_id": sync_broadcaster.leader_id,
                        "source": "wall",
                        "sent_at": time.time(),
                    }
                )
                try:
                    sync_broadcaster.sync_sock.sendto(
                        sync_packet.encode(),
                        (sync_broadcaster.broadcast_ip, sync_broadcaster.sync_port),
                    )
                except Exception as e:
                    if time.time() - last_send_error_at > 5.0:
                        log_warning(f"Remote: Failed to broadcast sync packet: {e}", component="remote")
                        last_send_error_at = time.time()

            time.sleep(config.tick_interval)

    threading.Thread(target=master_clock, daemon=True).start()

    command_manager.start_listening()
    command_manager.start_latency_probing()

    # Periodically broadcast discovery so leaders respond via unicast
    def _discover_loop():
        while True:
            log_info("Discover: broadcasting...", component="remote")
            command_manager.send_command({"type": "discover", "device_id": LOCAL_LEADER_ID})
            time.sleep(10)

    threading.Thread(target=_discover_loop, daemon=True).start()

    web_thread = threading.Thread(
        target=lambda: RobustRemoteServer(("0.0.0.0", 8080), RemoteHandler).serve_forever(),
        daemon=True,
    )
    web_thread.start()

    log_info("Remote Controller Web UI available at http://localhost:8080", component="remote")
    log_info(f"Default video from config: {cluster_state.current_video}", component="remote")


def ask_for_password() -> int:
    """Set the password from a terminal, for a controller without a screen."""
    try:
        password = getpass.getpass("New password for the kSync web page: ")
        if getpass.getpass("Once more: ") != password:
            raise ValueError("The two were not the same")
        login.set_password(password)
    except (ValueError, OSError) as exc:
        print(f"{exc}. Nothing was changed.")
        return 1
    print("Saved. Devices that were logged in have to log in again.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--set-password"]:
        sys.exit(ask_for_password())
    try:
        start_remote()
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        log_info("Shutting down remote controller...")
