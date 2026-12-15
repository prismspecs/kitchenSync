#!/usr/bin/env python3
"""
Video File Discovery and Management for kSync
Handles finding and managing video files from various sources
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional, List

from core.logger import log_info, log_warning, log_error


FILM_EXTENSIONS = (".mp4", ".avi", ".mov", ".mkv", ".wmv", ".flv", ".webm", ".m4v", ".hevc")


def is_film_name(filename: object) -> bool:
    """True for the bare name of a film. Names arrive from the network.
    "../ksync.ini" would reach outside media/, and since kSync's own folder is
    searched for films too, plain "ksync.ini" or "leader.py" must not pass."""
    return (
        isinstance(filename, str)
        and not any(char in filename for char in "/\\\0")
        and os.path.splitext(filename)[1].lower() in FILM_EXTENSIONS
    )


def is_subtitle_name(filename: object) -> bool:
    """True for the bare name of a subtitle file (.srt), which lives beside the
    videos. Names arrive from the network, so no folders and no hidden files."""
    return (
        isinstance(filename, str)
        and not any(char in filename for char in "/\\\0")
        and not filename.startswith(".")
        and filename.lower().endswith(".srt")
    )


class VideoFileManager:
    """Manages video file discovery, selection, and local caching"""

    SUPPORTED_EXTENSIONS = [
        ".mp4",
        ".avi",
        ".mov",
        ".mkv",
        ".wmv",
        ".flv",
        ".webm",
        ".m4v",
    ]

    def __init__(
        self,
        configured_file: str = "media/sync_test.mp4",
        usb_mount_point: Optional[str] = None,
        cache_dir: Optional[str] = None,
        scan_usb_drives: bool = True,
    ):
        self.configured_file = configured_file
        self.usb_mount_point = usb_mount_point
        # A screen plays from whatever stick is put in. The controller runs on
        # someone's own computer, so it looks only at usb_mount_point.
        self.scan_usb_drives = scan_usb_drives
        
        # Calculate project root (one level up from src/)
        # We also check the current working directory as a safety fallback
        try:
            self.project_root = Path(__file__).parent.parent.parent.resolve()
        except Exception:
            self.project_root = Path(os.getcwd()).resolve()
        
        # Prioritize absolute paths for stability
        self.fallback_sources = [
            str(self.project_root / "media"),
            str(Path(os.getcwd()).resolve() / "media"),
            str(self.project_root),
            str(Path(os.getcwd()).resolve()),
            "./media",
            "."
        ]
        
        # Remove duplicates while preserving order
        seen = set()
        self.fallback_sources = [x for x in self.fallback_sources if not (x in seen or seen.add(x))]
        
        self.cache_dir = cache_dir or os.path.expanduser("~/.cache/kitchensync")
        self.metadata_cache_file = os.path.join(self.cache_dir, "metadata_cache.json")
        self._metadata_cache = self._load_metadata_cache()

        self._cached_video_list = []
        self._last_scan_time = 0.0
        self._scan_interval = 10.0  # look for changed folders at most every 10 seconds
        self._last_check_time = 0.0
        self._last_fingerprint = None
        self._scan_lock = threading.Lock()
        self._is_scanning = False

        # Trigger initial background scan on startup
        self.trigger_background_scan(force=True)

    def _load_metadata_cache(self) -> dict:
        if os.path.exists(self.metadata_cache_file):
            try:
                with open(self.metadata_cache_file, "r") as f:
                    data = json.load(f)
                # Convert back to (filepath, mtime) cache keys
                cache = {}
                for filepath, entry in data.items():
                    mtime = entry.get("mtime", 0.0)
                    metadata = entry.get("metadata", {})
                    cache[(filepath, mtime)] = metadata
                return cache
            except Exception as e:
                log_warning(f"Failed to load metadata cache: {e}", "video")
        return {}

    def _save_metadata_cache(self) -> None:
        try:
            # Ensure cache dir exists
            os.makedirs(self.cache_dir, exist_ok=True)
            data = {}
            for (filepath, mtime), metadata in self._metadata_cache.items():
                data[filepath] = {
                    "mtime": mtime,
                    "metadata": metadata
                }
            with open(self.metadata_cache_file, "w") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            log_error(f"Failed to save metadata cache: {e}", "video")

    def find_video_file(self, target_file: Optional[str] = None, use_cache: bool = False) -> Optional[str]:
        """Find video file with intelligent fallback and optional caching"""
        search_log = []
        found_path = None
        
        # Use the provided target_file or fall back to the configured one
        file_to_find = target_file if target_file else self.configured_file

        # Step 1: Look for file on the specific USB mount point
        if self.usb_mount_point:
            usb_path = os.path.join(self.usb_mount_point, file_to_find)
            search_log.append(f"1. Specific USB path: {os.path.abspath(usb_path)}")
            if os.path.exists(usb_path):
                found_path = usb_path

        # Step 2: Look for file on all USB drives
        if not found_path:
            usb_mounts = self._get_usb_mount_points()
            if usb_mounts:
                for mount_point in usb_mounts:
                    usb_path = os.path.join(mount_point, file_to_find)
                    search_log.append(f"2. USB drive path: {os.path.abspath(usb_path)}")
                    if os.path.exists(usb_path):
                        found_path = usb_path
                        break
            else:
                search_log.append("2. No USB drives detected.")

        # Step 3: Look for file locally
        if not found_path:
            local_path = os.path.join(os.getcwd(), file_to_find)
            search_log.append(f"3. Local path: {local_path}")
            if os.path.exists(local_path):
                found_path = local_path

        # Step 4: Check local fallback directories
        if not found_path:
            for source in self.fallback_sources:
                fallback_path = os.path.join(source, file_to_find)
                search_log.append(f"4. Fallback directory: {os.path.abspath(fallback_path)}")
                if os.path.exists(fallback_path):
                    found_path = fallback_path
                    break

        # Step 5: Find any video file on the specific USB mount point (only if no target specified)
        if not found_path and not target_file and self.usb_mount_point:
            video_path = self._find_any_video_in_directory(self.usb_mount_point)
            search_log.append(
                f"5. Any video on specific USB: {os.path.abspath(self.usb_mount_point)}"
            )
            if video_path:
                found_path = video_path

        # Step 6: Find any video file on all USB drives (only if no target specified)
        if not found_path and not target_file:
            usb_mounts = self._get_usb_mount_points()
            if usb_mounts:
                for mount_point in usb_mounts:
                    video_path = self._find_any_video_in_directory(mount_point)
                    search_log.append(f"6. Any video on all USBs: {os.path.abspath(mount_point)}")
                    if video_path:
                        found_path = video_path
                        break

        # Step 7: Find any video file locally (only if no target specified)
        if not found_path and not target_file:
            for source in self.fallback_sources:
                video_path = self._find_any_video_in_directory(source)
                search_log.append(f"7. Any video in fallback source: {os.path.abspath(source)}")
                if video_path:
                    found_path = video_path
                    break

        if not found_path:
            log_error("Could not find any video file in search paths.", "video")
            for log in search_log:
                log_error(f"  Checked: {log}", "video")
            return None

        # Apply Caching if requested and file is external
        if use_cache and self._is_external_path(found_path):
            return self.cache_file(found_path)

        return found_path

    def cache_file(self, source_path: str) -> str:
        """Copy a file to local cache and return the local path"""
        try:
            if not os.path.exists(self.cache_dir):
                os.makedirs(self.cache_dir, exist_ok=True)

            filename = os.path.basename(source_path)
            cache_path = os.path.join(self.cache_dir, filename)

            # Check if cache is already valid (same size and mtime)
            if os.path.exists(cache_path):
                source_stat = os.stat(source_path)
                cache_stat = os.stat(cache_path)
                if (
                    source_stat.st_size == cache_stat.st_size
                    and abs(source_stat.st_mtime - cache_stat.st_mtime) < 1.0
                ):
                    log_info(f"Using cached file: {cache_path}", "video")
                    return cache_path

            # Copy file
            start_t = time.time()
            rsync_path = shutil.which("rsync")
            rsync_success = False
            if rsync_path:
                log_info(f"Caching file to local SD via rsync: {source_path} -> {cache_path}", "video")
                try:
                    subprocess.run([rsync_path, "-a", source_path, cache_path], check=True)
                    rsync_success = True
                except Exception as re:
                    log_warning(f"Local rsync failed ({re}). Falling back to shutil.copy2")
            
            if not rsync_success:
                log_info(f"Caching file to local SD: {source_path} -> {cache_path}", "video")
                shutil.copy2(source_path, cache_path)
            duration = time.time() - start_t
            
            size_mb = os.path.getsize(cache_path) / (1024 * 1024)
            speed = size_mb / duration if duration > 0 else 0
            log_info(f"Cache complete: {size_mb:.1f} MB in {duration:.1f}s ({speed:.1f} MB/s)", "video")

            return cache_path
        except Exception as e:
            log_error(f"Failed to cache file: {e}", "video")
            return source_path

    def _is_external_path(self, path: str) -> bool:
        """Check if a path is on an external drive (USB)"""
        abs_path = os.path.abspath(path)
        return "/media/" in abs_path or "/mnt/" in abs_path

    def find_all_video_files(self) -> List[str]:
        """Find all available video files"""
        video_files = []

        # Check USB drives
        for mount_point in self._get_usb_mount_points():
            video_files.extend(self._get_videos_in_directory(mount_point))

        # Check local directories
        for source in self.fallback_sources:
            if os.path.exists(source):
                video_files.extend(self._get_videos_in_directory(source))

        return list(set(video_files))  # Remove duplicates

    def find_subtitle_file(self, name: object) -> Optional[str]:
        """The path of a subtitle file, looked for where videos are looked for."""
        if not is_subtitle_name(name):
            return None
        folders = [self.usb_mount_point] if self.usb_mount_point else []
        folders += self._get_usb_mount_points() + [self.get_primary_video_dir()] + self.fallback_sources
        for folder in folders:
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                return path
        return None

    def get_primary_video_dir(self) -> str:
        """Get the primary directory where videos should be stored/managed"""
        if self.usb_mount_point and os.path.exists(self.usb_mount_point):
            return self.usb_mount_point
        
        # Fallback to first existing local source
        for source in self.fallback_sources:
            if os.path.exists(source):
                return os.path.abspath(source)
        
        # Default to ./media/
        os.makedirs("./media", exist_ok=True)
        return os.path.abspath("./media")

    def _discover_via_cli(self, filepath: str) -> dict:
        """Fallback to gst-discoverer-1.0 CLI to parse metadata"""
        metadata = {}
        try:
            res = subprocess.run(
                ["gst-discoverer-1.0", filepath],
                capture_output=True,
                text=True,
                timeout=5
            )
            if res.returncode == 0:
                lines = res.stdout.splitlines()
                video_codec = "unknown"
                audio_codec = "unknown"
                audio_tracks = 0
                width = 0
                height = 0
                duration = 0.0
                
                in_video = False
                in_audio = False
                
                for line in lines:
                    stripped = line.strip()
                    if stripped.startswith("Duration:"):
                        parts = stripped.split("Duration:")[1].strip().split(":")
                        if len(parts) == 3:
                            try:
                                h = float(parts[0])
                                m = float(parts[1])
                                s = float(parts[2])
                                duration = h * 3600 + m * 60 + s
                            except ValueError:
                                pass
                    elif _stream_match := re.match(r"(?i)(video|audio)(?:\s*#\d+)?\s*:\s*(.+)", stripped):
                        # Handles both legacy "Video: H.264" and modern
                        # (>=1.22) "video #1: H.265 (Main Profile)" formats
                        kind = _stream_match.group(1).lower()
                        codec = _stream_match.group(2).split("(")[0].strip().lower()
                        if kind == "video":
                            video_codec = codec
                        else:
                            audio_codec = codec
                            audio_tracks += 1
                    elif stripped.startswith("Video:"):
                        in_video = True
                        in_audio = False
                    elif stripped.startswith("Audio:"):
                        in_audio = True
                        in_video = False
                    elif line.startswith("  ") and not line.startswith("   ") and (in_video or in_audio):
                        codec = stripped.split("(")[0].strip().lower()
                        if in_video:
                            video_codec = codec
                        elif in_audio:
                            audio_codec = codec
                            audio_tracks += 1
                    elif stripped.startswith("Width:"):
                        try:
                            width = int(stripped.split(":")[1].strip())
                        except ValueError:
                            pass
                    elif stripped.startswith("Height:"):
                        try:
                            height = int(stripped.split(":")[1].strip())
                        except ValueError:
                            pass
                            
                metadata["duration"] = round(duration, 2)
                metadata["video_codec"] = video_codec
                metadata["audio_codec"] = audio_codec
                metadata["audio_tracks"] = audio_tracks
                metadata["width"] = width
                metadata["height"] = height
                # gst-discoverer prints "H.265 (Main Profile)" - strip dots so
                # the codec check matches (the dotted form made the same file
                # show as Non-HEVC on devices that hit this fallback path)
                codec_compact = video_codec.replace(".", "")
                if "h265" in codec_compact or "hevc" in codec_compact:
                    metadata["is_optimized"] = True
        except Exception as e:
            log_warning(f"Metadata CLI discovery failed: {e}", "video")
        return metadata

    def _discover_via_ffprobe(self, filepath: str) -> dict:
        """Fallback to ffprobe CLI to parse metadata"""
        metadata = {}
        try:
            cmd = [
                "ffprobe",
                "-v", "error",
                "-show_entries", "format=duration:stream=codec_name,width,height,codec_type",
                "-of", "json",
                filepath
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if res.returncode == 0:
                import json
                data = json.loads(res.stdout)
                
                fmt = data.get("format", {})
                duration = float(fmt.get("duration", 0.0))
                
                video_codec = "unknown"
                audio_codec = "unknown"
                audio_tracks = 0
                width = 0
                height = 0
                
                for stream in data.get("streams", []):
                    t = stream.get("codec_type")
                    codec = stream.get("codec_name", "unknown")
                    if t == "video":
                        video_codec = codec
                        width = int(stream.get("width", 0))
                        height = int(stream.get("height", 0))
                    elif t == "audio":
                        audio_codec = codec
                        audio_tracks += 1
                        
                metadata["duration"] = round(duration, 2)
                metadata["video_codec"] = video_codec
                metadata["audio_codec"] = audio_codec
                metadata["audio_tracks"] = audio_tracks
                metadata["width"] = width
                metadata["height"] = height
                if "h265" in video_codec or "hevc" in video_codec:
                    metadata["is_optimized"] = True
        except Exception as e:
            log_warning(f"Metadata ffprobe discovery failed: {e}", "video")
        return metadata

    def get_metadata(self, filepath: str) -> dict:
        """Get video/audio metadata using GStreamer Discoverer if available, falling back to CLIs"""
        if not filepath or not os.path.exists(filepath):
            return {}
            
        try:
            mtime = os.stat(filepath).st_mtime
            cache_key = (filepath, mtime)
            if hasattr(self, "_metadata_cache") and cache_key in self._metadata_cache:
                return self._metadata_cache[cache_key]
        except Exception:
            mtime = 0
            cache_key = (filepath, mtime)
            
        metadata = {
            "duration": 0.0,
            "video_codec": "unknown",
            "audio_codec": "unknown",
            "audio_tracks": 0,
            "width": 0,
            "height": 0,
            "is_optimized": False,
            "format": os.path.splitext(filepath)[1].lower()
        }
        
        try:
            import gi
            gi.require_version('Gst', '1.0')
            gi.require_version('GstPbutils', '1.0')
            from gi.repository import Gst, GstPbutils
            
            if not Gst.is_initialized():
                Gst.init(None)
                
            disc = GstPbutils.Discoverer.new(Gst.SECOND * 2)
            uri = Path(filepath).absolute().as_uri()
            info = disc.discover_uri(uri)
            
            if info:
                metadata["duration"] = round(info.get_duration() / Gst.SECOND, 2)
                
                v_streams = info.get_video_streams()
                if v_streams:
                    v_stream = v_streams[0]
                    metadata["width"] = v_stream.get_width()
                    metadata["height"] = v_stream.get_height()
                    caps = v_stream.get_caps()
                    if caps and caps.get_size() > 0:
                        codec_name = caps.get_structure(0).get_name()
                        metadata["video_codec"] = codec_name.replace("video/", "").replace("x-", "")
                        if "h265" in codec_name or "hevc" in codec_name:
                            metadata["is_optimized"] = True
                            
                a_streams = info.get_audio_streams()
                metadata["audio_tracks"] = len(a_streams)
                if a_streams:
                    caps = a_streams[0].get_caps()
                    if caps and caps.get_size() > 0:
                        codec_name = caps.get_structure(0).get_name()
                        metadata["audio_codec"] = codec_name.replace("audio/", "").replace("x-", "")
        except Exception:
            pass
            
        # Fallback 1: gst-discoverer-1.0 CLI
        if metadata["video_codec"] == "unknown" or metadata["duration"] == 0.0:
            cli_meta = self._discover_via_cli(filepath)
            if cli_meta:
                metadata.update({k: v for k, v in cli_meta.items() if v not in (0.0, "unknown", 0)})
                
        # Fallback 2: ffprobe CLI
        if metadata["video_codec"] == "unknown" or metadata["duration"] == 0.0:
            ff_meta = self._discover_via_ffprobe(filepath)
            if ff_meta:
                metadata.update({k: v for k, v in ff_meta.items() if v not in (0.0, "unknown", 0)})
                
        if not hasattr(self, "_metadata_cache"):
            self._metadata_cache = {}
        self._metadata_cache[cache_key] = metadata
        self._save_metadata_cache()
        return metadata

    def trigger_background_scan(self, force: bool = False):
        """Trigger an asynchronous background scan of media files"""
        with self._scan_lock:
            if self._is_scanning:
                return
            # Only perform scan if explicitly forced, or if the cache is currently empty
            if not force and len(self._cached_video_list) > 0:
                return
            self._is_scanning = True

        def run_scan():
            try:
                fingerprint = self._local_fingerprint()
                video_files = self._perform_scan()
                with self._scan_lock:
                    self._cached_video_list = video_files
                    self._last_scan_time = time.time()
                    self._last_fingerprint = fingerprint
            except Exception as e:
                log_error(f"Background media scan failed: {e}", "video")
            finally:
                with self._scan_lock:
                    self._is_scanning = False

        thread = threading.Thread(target=run_scan, daemon=True)
        thread.start()

    def list_videos(self) -> List[dict]:
        """List all available video files with metadata (non-blocking background cache)"""
        self._rescan_if_changed()
        self.trigger_background_scan()
        with self._scan_lock:
            return list(self._cached_video_list)

    def _rescan_if_changed(self):
        """Scan again when a video appeared, went or changed in a local folder
        since the last scan, for example one copied there by hand. Without this
        the list stays as it was at startup. Looks at most every _scan_interval."""
        now = time.time()
        with self._scan_lock:
            if self._is_scanning or now - self._last_check_time < self._scan_interval:
                return
            self._last_check_time = now
            last = self._last_fingerprint
        if self._local_fingerprint() != last:
            self.trigger_background_scan(force=True)

    def _local_fingerprint(self) -> tuple:
        """Path, size and time of every video in the local folders: cheap to read."""
        entries = []
        for source in self.fallback_sources:
            for path in self._get_videos_in_directory(source):
                try:
                    stats = os.stat(path)
                except OSError:
                    continue
                entries.append((os.path.abspath(path), stats.st_size, stats.st_mtime))
        return tuple(sorted(set(entries)))

    def _perform_scan(self) -> List[dict]:
        """Actual media scanning logic (run in background thread)"""
        video_files = []
        seen_names = set()

        log_info(f"Scanning for videos in fallback sources: {self.fallback_sources}", "video")

        # Check USB drives
        usb_mounts = self._get_usb_mount_points()
        for mount_point in usb_mounts:
            vids = self._get_videos_in_directory(mount_point)
            log_info(f"Found {len(vids)} videos on USB mount: {mount_point}", "video")
            for vid_path in vids:
                name = os.path.basename(vid_path)
                if name not in seen_names:
                    try:
                        stats = os.stat(vid_path)
                        meta = self.get_metadata(vid_path)
                        video_files.append({
                            "name": name,
                            "path": vid_path,
                            "size": stats.st_size,
                            "mtime": stats.st_mtime,
                            "location": "usb",
                            **meta
                        })
                        seen_names.add(name)
                    except Exception as e:
                        log_error(f"Error reading video metadata for {vid_path}: {e}", "video")

        # Check local directories
        for source in self.fallback_sources:
            if os.path.exists(source):
                vids = self._get_videos_in_directory(source)
                log_info(f"Found {len(vids)} videos in local source: {source}", "video")
                for vid_path in vids:
                    name = os.path.basename(vid_path)
                    if name not in seen_names:
                        try:
                            stats = os.stat(vid_path)
                            meta = self.get_metadata(vid_path)
                            video_files.append({
                                "name": name,
                                "path": os.path.abspath(vid_path),
                                "size": stats.st_size,
                                "mtime": stats.st_mtime,
                                "location": "local",
                                **meta
                            })
                            seen_names.add(name)
                        except Exception as e:
                            log_error(f"Error reading video metadata for {vid_path}: {e}", "video")
            else:
                log_warning(f"Local source directory does not exist: {source}", "video")

        # Clean up metadata cache of files that no longer exist
        seen_paths = set(v["path"] for v in video_files)
        stale_keys = [k for k in self._metadata_cache.keys() if k[0] not in seen_paths]
        for k in stale_keys:
            del self._metadata_cache[k]

        self._save_metadata_cache()
        return sorted(video_files, key=lambda x: x["name"])

    def delete_video(self, filename: str) -> bool:
        """Delete a video file by name from any discovered location"""
        if not is_film_name(filename):
            log_warning(f"Refused to delete {filename!r}: not a film", "video")
            return False
        deleted = False
        # Search all possible locations
        locations = self._get_usb_mount_points() + self.fallback_sources
        
        for loc in locations:
            if not os.path.exists(loc):
                continue
            
            target = os.path.join(loc, filename)
            if os.path.exists(target):
                try:
                    os.remove(target)
                    log_info(f"Deleted video: {target}", "video")
                    deleted = True
                    self.trigger_background_scan(force=True)
                except Exception as e:
                    log_error(f"Failed to delete {target}: {e}", "video")
        
        return deleted

    def _get_usb_mount_points(self) -> List[str]:
        """Get all USB mount points"""
        if not self.scan_usb_drives:
            return [self.usb_mount_point] if self.usb_mount_point else []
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
                            if os.path.exists(mount_point) and os.path.isdir(
                                mount_point
                            ):
                                mount_points.append(mount_point)
        except Exception as e:
            pass  # Ignore USB mount errors
        return mount_points

    def _find_any_video_in_directory(self, directory: str) -> Optional[str]:
        """Find any video file in a directory (case-insensitive)"""
        vids = self._get_videos_in_directory(directory)
        return vids[0] if vids else None

    def _get_videos_in_directory(self, directory: str) -> List[str]:
        """Get all video files in a directory (case-insensitive)"""
        if not os.path.exists(directory):
            return []

        videos = []
        try:
            # Get all files and filter manually for case-insensitivity
            all_files = os.listdir(directory)
            for filename in all_files:
                file_path = os.path.join(directory, filename)
                if os.path.isfile(file_path):
                    ext = os.path.splitext(filename)[1].lower()
                    if ext in self.SUPPORTED_EXTENSIONS:
                        videos.append(file_path)
        except Exception as e:
            log_error(f"Error scanning directory {directory}: {e}", "video")
            
        return videos

    @staticmethod
    def validate_video_file(video_path: str) -> bool:
        """Validate that a video file exists and is accessible"""
        if not video_path or not os.path.exists(video_path):
            return False

        try:
            # Check if file is readable
            with open(video_path, "rb") as f:
                f.read(1024)  # Try to read first 1KB
            return True
        except Exception:
            return False
