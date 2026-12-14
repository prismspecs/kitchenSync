#!/usr/bin/env python3
"""
Keeps a kSync screen lit.

Two jobs, both on a node that owns its X session:

1. Turn on a display that was plugged in or switched on after X started. X only
   sets a mode for displays it finds at startup, so a TV switched on later stays
   dark while the video plays to nobody.
2. Paint the kSync idle screen on the desktop itself. The video window covers it
   while a video plays, so it shows exactly when nothing else does: during boot,
   with no video, after Stop, after a failure.

It runs as its own process: whatever goes wrong here cannot stop playback. It
reads the kernel's display status from /sys, which costs nothing. `xrandr`, which
probes the display and can make a playing video stutter, runs only when a
connected display is off.
"""

import ctypes
import ctypes.util
import fcntl
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.logger import log_info, log_warning

IDLE_IMAGE = Path(__file__).resolve().parent / "assets" / "idle-screen.png"
CUSTOM_IMAGE_NAME = "desktop-background.png"
DRM_DIR = Path("/sys/class/drm")

CHECK_SECONDS = 2.0
# A display that refuses to turn on must not be probed on every check.
RETRY_SECONDS = 30.0


def owns_the_display() -> bool:
    """True on a kSync node, False on somebody's desktop computer, where
    changing the wallpaper or the display layout would be rude."""
    return bool(os.environ.get("DISPLAY")) and not any(
        os.environ.get(name) for name in ("WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP")
    )


def start_screen_keeper(usb_mount_point: Optional[str] = None) -> None:
    """Start the keeper in the background. Safe to call on every launch: a
    second copy sees the first one's lock and leaves."""
    if not owns_the_display():
        return
    custom = Path(usb_mount_point) / CUSTOM_IMAGE_NAME if usb_mount_point else None
    image = custom if custom and custom.is_file() else IDLE_IMAGE
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(image)],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        log_warning(f"Screen keeper did not start: {exc}", component="screen")


# ---------- Displays ----------

def read_connectors(drm_dir: Path = DRM_DIR) -> Dict[str, Tuple[str, str]]:
    """{connector: (status, enabled)} as the kernel sees it, without probing."""
    connectors = {}
    for path in sorted(drm_dir.glob("card*-*")):
        try:
            connectors[path.name] = (
                (path / "status").read_text().strip(),
                (path / "enabled").read_text().strip(),
            )
        except OSError:
            continue
    return connectors


def has_dark_display(connectors: Dict[str, Tuple[str, str]]) -> bool:
    return ("connected", "disabled") in connectors.values()


def dark_outputs(xrandr_text: str) -> List[str]:
    """Names of outputs that are connected but have no mode set."""
    names = []
    for line in xrandr_text.splitlines():
        match = re.match(r"(\S+) connected\b(.*)", line)
        if match and not re.search(r"\d+x\d+\+\d+\+\d+", match.group(2)):
            names.append(match.group(1))
    return names


def turn_on_dark_outputs() -> None:
    try:
        listing = subprocess.run(["xrandr"], capture_output=True, text=True, timeout=15)
        for name in dark_outputs(listing.stdout):
            result = subprocess.run(
                ["xrandr", "--output", name, "--auto"],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0:
                # A warning so that it shows in the Logs tab without verbose logging.
                log_warning(f"{name} was connected but dark. Turned it on.", component="screen")
            else:
                log_warning(f"Could not turn on {name}: {result.stderr.strip()}", component="screen")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log_warning(f"Could not check displays: {exc}", component="screen")


# ---------- Idle screen ----------

def scaled_pixels(image: Path, width: int, height: int) -> Optional[bytes]:
    """The image at exactly width x height as 32-bit BGRx, letterboxed in black.
    Uses GStreamer's command-line tool, which every node already has."""
    with tempfile.TemporaryDirectory(prefix="ksync-idle-") as folder:
        raw = Path(folder) / "screen.bgrx"
        command = [
            "gst-launch-1.0", "-q", "filesrc", f"location={image}", "!", "decodebin", "!",
            "videoconvert", "!", "videoscale", "method=lanczos", "add-borders=true", "!",
            f"video/x-raw,format=BGRx,width={width},height={height},pixel-aspect-ratio=1/1", "!",
            "filesink", f"location={raw}",
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
            pixels = raw.read_bytes()
        except (OSError, subprocess.TimeoutExpired) as exc:
            log_warning(f"Could not prepare the idle screen: {exc}", component="screen")
            return None
    if len(pixels) != width * height * 4:
        log_warning(f"Could not prepare the idle screen: {result.stderr.strip()[-300:]}", component="screen")
        return None
    return pixels


def paint_desktop(image: Path) -> bool:
    """Make the image the X desktop background. The server keeps it after we
    disconnect, so nothing has to stay running to hold it there."""
    library = ctypes.util.find_library("X11")
    if not library:
        log_warning("Could not show the idle screen: libX11 is missing", component="screen")
        return False
    x11 = ctypes.CDLL(library)
    pointer, ulong, uint, integer = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_int
    for name, result, arguments in (
        ("XOpenDisplay", pointer, [ctypes.c_char_p]),
        ("XDefaultRootWindow", ulong, [pointer]),
        ("XDefaultVisual", pointer, [pointer, integer]),
        ("XDefaultDepth", integer, [pointer, integer]),
        ("XGetGeometry", integer, [pointer, ulong, pointer, pointer, pointer, pointer, pointer, pointer, pointer]),
        ("XCreateImage", pointer, [pointer, pointer, uint, integer, integer, pointer, uint, uint, integer, integer]),
        ("XCreatePixmap", ulong, [pointer, ulong, uint, uint, uint]),
        ("XDefaultGC", pointer, [pointer, integer]),
        ("XPutImage", integer, [pointer, ulong, pointer, pointer, integer, integer, integer, integer, uint, uint]),
        ("XSetWindowBackgroundPixmap", integer, [pointer, ulong, ulong]),
        ("XClearWindow", integer, [pointer, ulong]),
        ("XCloseDisplay", integer, [pointer]),
    ):
        function = getattr(x11, name)
        function.restype, function.argtypes = result, arguments

    display = x11.XOpenDisplay(None)
    if not display:
        log_warning("Could not show the idle screen: no X display", component="screen")
        return False
    try:
        root, depth = x11.XDefaultRootWindow(display), x11.XDefaultDepth(display, 0)
        if depth != 24:
            log_warning(f"Could not show the idle screen: unsupported colour depth {depth}", component="screen")
            return False
        width, height = uint(), uint()
        unused = [ctypes.byref(kind()) for kind in (ulong, integer, integer, uint, uint)]
        x11.XGetGeometry(
            display, root, *unused[:3], ctypes.byref(width), ctypes.byref(height), *unused[3:]
        )
        pixels = scaled_pixels(image, width.value, height.value)
        if not pixels:
            return False
        z_pixmap, bits_per_row_unit = 2, 32
        picture = x11.XCreateImage(
            display, x11.XDefaultVisual(display, 0), depth, z_pixmap, 0,
            ctypes.cast(ctypes.c_char_p(pixels), pointer), width, height, bits_per_row_unit, 0,
        )
        canvas = x11.XCreatePixmap(display, root, width, height, depth)
        x11.XPutImage(display, canvas, x11.XDefaultGC(display, 0), picture, 0, 0, 0, 0, width, height)
        x11.XSetWindowBackgroundPixmap(display, root, canvas)
        x11.XClearWindow(display, root)
        log_info(f"Idle screen painted at {width.value}x{height.value}", component="screen")
        return True
    finally:
        x11.XCloseDisplay(display)


# ---------- Process ----------

def run(image: Path) -> None:
    # X errors end a process, so painting happens in a short-lived child.
    def paint() -> None:
        subprocess.run([sys.executable, __file__, "--paint", str(image)], timeout=60, check=False)

    last_seen, last_attempt = None, float("-inf")
    while True:
        seen = read_connectors()
        dark = has_dark_display(seen)
        if seen != last_seen or (dark and time.monotonic() - last_attempt > RETRY_SECONDS):
            if dark:
                last_attempt = time.monotonic()
                turn_on_dark_outputs()
                seen = read_connectors()
            try:
                # The desktop changes size with the display, so paint it again.
                paint()
            except (OSError, subprocess.TimeoutExpired) as exc:
                log_warning(f"Could not show the idle screen: {exc}", component="screen")
            last_seen = seen
        time.sleep(CHECK_SECONDS)


def main() -> None:
    if sys.argv[1:2] == ["--paint"]:
        sys.exit(0 if paint_desktop(Path(sys.argv[2])) else 1)

    display = re.sub(r"\W", "_", os.environ.get("DISPLAY", ""))
    lock = open(Path(tempfile.gettempdir()) / f"ksync-screen-{os.getuid()}-{display}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    os.nice(19)  # never compete with playback
    run(Path(sys.argv[1]) if len(sys.argv) > 1 else IDLE_IMAGE)


if __name__ == "__main__":
    main()
