"""Send one of this device's videos to the controller, which asked for it."""
import http.client
import os
from typing import Optional
from urllib.parse import urlsplit

from core.logger import log_info, log_warning
from networking.transfers import start_once
from video.file_manager import is_film_name

CHUNK_BYTES = 1024 * 1024
SOCKET_TIMEOUT = 30


def find_film(video_manager, filename: object) -> Optional[str]:
    """The path of a video in this device's own list, found by its exact name.
    Nothing else is ever sent, whatever the request says."""
    if not is_film_name(filename):
        return None
    for item in video_manager.list_videos():
        if item.get("name") == filename:
            path = item.get("path")
            if path and os.path.isfile(path):
                return path
    return None


def send_file(path: str, url: str, chunk: int = CHUNK_BYTES) -> int:
    """PUT a file to url with its length. Returns the HTTP status."""
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError("The link is not an http address")
    size = os.path.getsize(path)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=SOCKET_TIMEOUT)
    try:
        connection.putrequest("PUT", target)
        connection.putheader("Content-Length", str(size))
        connection.putheader("Content-Type", "application/octet-stream")
        connection.endheaders()
        with open(path, "rb") as handle:
            while True:
                block = handle.read(chunk)
                if not block:
                    break
                connection.send(block)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def handle_send_request(video_manager, msg: dict, component: str) -> None:
    """Start sending the video the controller asked for, in a thread."""
    filename, url = msg.get("filename"), msg.get("target_url")
    path = find_film(video_manager, filename)
    if not path or not isinstance(url, str):
        log_warning(f"Send request for {filename!r} ignored: not one of this device's videos", component=component)
        return

    def run() -> None:
        try:
            status = send_file(path, url)
            if status != 200:
                log_warning(f"Sending {filename} was refused with status {status}", component=component)
        except Exception as exc:
            log_warning(f"Sending {filename} failed: {exc}", component=component)

    if not start_once(f"send:{filename}", run):
        log_info(f"Already sending {filename}; the repeated request is ignored", component=component)
