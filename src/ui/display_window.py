#!/usr/bin/env python3
"""
A bare X window that covers exactly one display, for a player to draw in.

With one picture, the window manager makes the player's own window fullscreen.
With several, each must land on a particular display, and the window manager only
knows "fullscreen", not where. So these windows bypass it.
"""

import ctypes
import ctypes.util
import threading
from typing import Optional, Tuple

Place = Tuple[int, int, int, int]  # x, y, width, height

_lock = threading.Lock()
_x11: Optional[ctypes.CDLL] = None
_display: Optional[int] = None
_error_handler = None


class _WindowAttributes(ctypes.Structure):
    _fields_ = [
        ("background_pixmap", ctypes.c_ulong), ("background_pixel", ctypes.c_ulong),
        ("border_pixmap", ctypes.c_ulong), ("border_pixel", ctypes.c_ulong),
        ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int),
        ("event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("colormap", ctypes.c_ulong),
        ("cursor", ctypes.c_ulong),
    ]


class _Color(ctypes.Structure):
    _fields_ = [
        ("pixel", ctypes.c_ulong), ("red", ctypes.c_ushort), ("green", ctypes.c_ushort),
        ("blue", ctypes.c_ushort), ("flags", ctypes.c_char), ("pad", ctypes.c_char),
    ]


def _connect() -> bool:
    """Open one X connection for all windows. Call with the lock held."""
    global _x11, _display, _error_handler
    if _display:
        return True
    library = ctypes.util.find_library("X11")
    if not library:
        return False
    x11 = ctypes.CDLL(library)
    pointer, ulong, uint, integer = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_int
    for name, result, arguments in (
        ("XInitThreads", integer, []),
        ("XOpenDisplay", pointer, [ctypes.c_char_p]),
        ("XDefaultRootWindow", ulong, [pointer]),
        ("XCreateWindow", ulong, [pointer, ulong, integer, integer, uint, uint, uint, integer, uint, pointer, ulong, pointer]),
        ("XStoreName", integer, [pointer, ulong, ctypes.c_char_p]),
        ("XMapRaised", integer, [pointer, ulong]),
        ("XUnmapWindow", integer, [pointer, ulong]),
        ("XMoveResizeWindow", integer, [pointer, ulong, integer, integer, uint, uint]),
        ("XDestroyWindow", integer, [pointer, ulong]),
        ("XCreateBitmapFromData", ulong, [pointer, ulong, ctypes.c_char_p, uint, uint]),
        ("XCreatePixmapCursor", ulong, [pointer, ulong, ulong, pointer, pointer, uint, uint]),
        ("XSync", integer, [pointer, integer]),
        ("XSetErrorHandler", pointer, [pointer]),
    ):
        function = getattr(x11, name)
        function.restype, function.argtypes = result, arguments
    x11.XInitThreads()
    # Left alone, Xlib ends the whole program at the first error, for example
    # when a display disappears while its window is being moved.
    _error_handler = ctypes.CFUNCTYPE(integer, pointer, pointer)(lambda display, event: 0)
    x11.XSetErrorHandler(ctypes.cast(_error_handler, pointer))
    display = x11.XOpenDisplay(None)
    if not display:
        return False
    _x11, _display = x11, display
    return True


class DisplayWindow:
    """A black window without frame or pointer, above everything else. Hidden
    until show(): while nothing plays, the idle screen should be seen."""

    def __init__(self, place: Place, title: str = "kSync"):
        self.place = place
        self.xid = 0
        x, y, width, height = place
        with _lock:
            if not _connect():
                raise OSError("no X display")
            root = _x11.XDefaultRootWindow(_display)
            blank = _x11.XCreateBitmapFromData(_display, root, b"\0" * 8, 8, 8)
            black = _Color()
            cursor = _x11.XCreatePixmapCursor(_display, blank, blank, ctypes.byref(black), ctypes.byref(black), 0, 0)
            wanted = _WindowAttributes(background_pixel=0, override_redirect=1, cursor=cursor)
            back_pixel, override_redirect, with_cursor = 1 << 1, 1 << 9, 1 << 14
            self.xid = _x11.XCreateWindow(
                _display, root, x, y, width, height, 0, 0, 0, None,
                back_pixel | override_redirect | with_cursor, ctypes.byref(wanted),
            )
            _x11.XStoreName(_display, self.xid, title.encode("ascii", errors="replace"))
            _x11.XSync(_display, 0)

    def show(self) -> None:
        self._do("XMapRaised")

    def hide(self) -> None:
        self._do("XUnmapWindow")

    def _do(self, request: str) -> None:
        with _lock:
            if self.xid:
                getattr(_x11, request)(_display, self.xid)
                _x11.XSync(_display, 0)

    def move(self, place: Place) -> None:
        with _lock:
            if self.xid:
                _x11.XMoveResizeWindow(_display, self.xid, *place)
                _x11.XSync(_display, 0)
        self.place = place

    def close(self) -> None:
        with _lock:
            if self.xid:
                _x11.XDestroyWindow(_display, self.xid)
                _x11.XSync(_display, 0)
                self.xid = 0
