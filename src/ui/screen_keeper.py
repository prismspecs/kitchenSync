#!/usr/bin/env python3
"""
Keeps a kSync screen lit.

Two jobs, both on a node that owns its X session:

1. Arrange the displays (displays.py): the same picture on all of them, or each
   in its own place. That includes turning on one that was plugged in or switched
   on after X started. X only sets a mode for displays it finds at startup, so a
   TV switched on later stays dark while the video plays to nobody.
2. Paint the kSync idle screen on the desktop itself. The video window covers it
   while a video plays, so it shows exactly when nothing else does: during boot,
   with no video, after Stop, after a failure.

It runs as its own process: whatever goes wrong here cannot stop playback. It
reads the kernel's display status from /sys, which costs nothing. `xrandr`, which
probes the displays and can make a playing video stutter, runs only when a display
was plugged in or is off.
"""

import configparser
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
from ui.displays import SEPARATE, Output, arrange, display_mode, owns_the_display, read_outputs

IDLE_IMAGE = Path(__file__).resolve().parent / "assets" / "idle-screen.png"
CUSTOM_IMAGE_NAME = "desktop-background.png"
DRM_DIR = Path("/sys/class/drm")
# Read again and again: this process outlives the kSync that saves a new setting.
SETTINGS = Path("ksync.ini")

CHECK_SECONDS = 2.0
# A display that refuses to turn on must not be probed on every check.
RETRY_SECONDS = 30.0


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


def has_new_display(before: Dict[str, Tuple[str, str]], now: Dict[str, Tuple[str, str]]) -> bool:
    return any(
        status == "connected" and before.get(name, ("",))[0] != "connected"
        for name, (status, _) in now.items()
    )


def wanted_mode(settings: Path) -> str:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(settings)
        return display_mode(parser.get("KITCHENSYNC", "display_mode", fallback=""))
    except (OSError, configparser.Error):
        return display_mode("")


def _xrandr(arguments: List[str]) -> str:
    """Run xrandr. Returns what went wrong, "" if nothing did."""
    result = subprocess.run(["xrandr", *arguments], capture_output=True, text=True, timeout=15)
    return "" if result.returncode == 0 else result.stderr.strip() or f"xrandr returned {result.returncode}"


def arrange_displays(mode: str, probe: bool) -> None:
    try:
        outputs = read_outputs(probe=probe)
        changes = arrange(outputs, mode)
        if not changes:
            return
        # In one go, so that each display goes black only once. If X refuses, one
        # display may be to blame, and the others should still work.
        if _xrandr([argument for change in changes for argument in change]):
            for change in changes:
                problem = _xrandr(change)
                if problem:
                    log_warning(f"Could not arrange {change[1]}: {problem}", component="screen")
        _log_result(outputs, mode)
    except (OSError, subprocess.SubprocessError) as exc:
        log_warning(f"Could not check displays: {exc}", component="screen")


def _log_result(before: List[Output], mode: str) -> None:
    was_lit = {output.name for output in before if output.lit}
    lit = [output for output in read_outputs() if output.lit and output.connected]
    for output in lit:
        if output.name not in was_lit:
            # A warning so that it shows in the Logs tab without verbose logging.
            log_warning(f"{output.name} was connected but dark. Turned it on.", component="screen")
    if len(lit) > 1:
        what = "Each display has its own film" if mode == SEPARATE else "All displays show the same film"
        places = ", ".join("%s %dx%d at %d,%d" % (o.name, *o.size, *o.position) for o in lit)
        log_warning(f"{what}: {places}", component="screen")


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


def idle_places(outputs: List[Output], width: int, height: int) -> List[Tuple[int, int, int, int]]:
    """Where on the desktop the idle picture goes: once per display. On the whole
    desktop while no display is lit."""
    places = {(*output.position, *output.size) for output in outputs if output.lit}
    inside = [(x, y, w, h) for x, y, w, h in sorted(places) if x + w <= width and y + h <= height]
    return inside or [(0, 0, width, height)]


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
        ("XFillRectangle", integer, [pointer, ulong, pointer, integer, integer, uint, uint]),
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
        try:
            outputs = read_outputs()
        except (OSError, subprocess.SubprocessError):
            outputs = []
        z_pixmap, bits_per_row_unit = 2, 32
        canvas = x11.XCreatePixmap(display, root, width, height, depth)
        brush = x11.XDefaultGC(display, 0)  # black to begin with
        x11.XFillRectangle(display, canvas, brush, 0, 0, width, height)
        pictures = {}
        for x, y, w, h in idle_places(outputs, width.value, height.value):
            if (w, h) not in pictures:
                pictures[w, h] = scaled_pixels(image, w, h)
            pixels = pictures[w, h]
            if not pixels:
                return False
            picture = x11.XCreateImage(
                display, x11.XDefaultVisual(display, 0), depth, z_pixmap, 0,
                ctypes.cast(ctypes.c_char_p(pixels), pointer), w, h, bits_per_row_unit, 0,
            )
            x11.XPutImage(display, canvas, brush, picture, 0, 0, x, y, w, h)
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

    last, last_attempt = ({}, None), float("-inf")
    while True:
        connectors, mode = read_connectors(), wanted_mode(SETTINGS)
        dark = has_dark_display(connectors)
        if (connectors, mode) != last or (dark and time.monotonic() - last_attempt > RETRY_SECONDS):
            last_attempt = time.monotonic()
            arrange_displays(mode, probe=dark or has_new_display(last[0], connectors))
            try:
                # The desktop changes size with the displays, so paint it again.
                paint()
            except (OSError, subprocess.TimeoutExpired) as exc:
                log_warning(f"Could not show the idle screen: {exc}", component="screen")
            last = read_connectors(), mode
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
