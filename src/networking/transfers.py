"""One transfer of a file at a time.

The controller sends every command twice, straight to the device and as a
broadcast (communication.py, send_command), so a device hears each "fetch this
file" and "send this file" twice. Two downloads writing one file scramble it:
the second finds part of the file, asks for the rest and appends it while the
first is still writing. A repeat that arrives while the first is running is
dropped here.
"""
import threading
from typing import Callable

_running: set = set()
_lock = threading.Lock()


def start_once(key: str, work: Callable[[], None]) -> bool:
    """Run work in a thread, unless work under the same key is still running.
    Returns whether it started."""
    with _lock:
        if key in _running:
            return False
        _running.add(key)

    def run() -> None:
        try:
            work()
        finally:
            with _lock:
                _running.discard(key)

    threading.Thread(target=run, daemon=True).start()
    return True
