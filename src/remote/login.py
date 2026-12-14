"""Who may use the web UI.

The computer the controller runs on needs no password: whoever sits there can
change its files anyway. Every other device does, and until a password has been
set they are all refused.

This guards the web page only. The screens still obey anyone who can send UDP to
port 5006 on the same network.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 200
SESSION_SECONDS = 30 * 24 * 3600
LINK_SECONDS = 12 * 3600  # a long film over slow WiFi, with resumes
FREE_TRIES = 5
WAIT_SECONDS = 30
THIS_COMPUTER = {"localhost", "127.0.0.1", "[::1]"}


class TooManyTries(Exception):
    """Too many wrong passwords from one address."""


def _hash(password: str, salt: bytes) -> bytes:
    # The same password typed on a phone and a laptop can differ in how accents
    # are stored.
    text = unicodedata.normalize("NFKC", password).encode()
    return hashlib.scrypt(text, salt=salt, n=2**14, r=8, p=1)


def _sign(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def is_this_computer(address: str, headers) -> bool:
    """True for a browser on the computer the controller runs on.

    The address alone does not prove it. A website can point its own name at
    127.0.0.1, which the Host header reveals, and a proxy makes every visitor
    look local."""
    if not (address.startswith("127.") or address == "::1"):
        return False
    if headers.get("X-Forwarded-For") or headers.get("Forwarded"):
        return False
    host = (headers.get("Host") or "").lower()
    name = host if host.endswith("]") else host.rsplit(":", 1)[0]
    return name in THIS_COMPUTER


def is_from_another_site(headers) -> bool:
    """True if a browser says that a page from elsewhere sent this request."""
    origin = headers.get("Origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc.lower() != (headers.get("Host") or "").lower()


class Login:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._link_key = secrets.token_bytes(32)
        self._tries: Dict[str, list] = {}
        self._tries_lock = threading.Lock()
        self._hash_lock = threading.Lock()

    # The file is read every time, so a password set from the command line
    # counts at once.
    def _read(self) -> Optional[Dict[str, bytes]]:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            values = {name: base64.b64decode(saved[name]) for name in ("salt", "hash", "key")}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return values if all(values.values()) else None

    @property
    def has_password(self) -> bool:
        return self._read() is not None

    def set_password(self, password: object) -> None:
        """Save a new password. Everyone who was logged in has to log in again."""
        if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise ValueError(f"Use at most {MAX_PASSWORD_LENGTH} characters")
        salt = secrets.token_bytes(16)
        values = {"salt": salt, "hash": _hash(password, salt), "key": secrets.token_bytes(32)}
        text = json.dumps({name: base64.b64encode(value).decode() for name, value in values.items()})
        temporary = self.path.with_name(f"{self.path.name}.{secrets.token_hex(4)}.tmp")
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        temporary.replace(self.path)

    def check(self, password: object, address: str) -> bool:
        """True if the password is right. Raises TooManyTries when guessing."""
        saved = self._read()
        if saved is None or not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
            return False
        self._count_try(address)
        with self._hash_lock:  # each hash takes 16 MB
            right = hmac.compare_digest(_hash(password, saved["salt"]), saved["hash"])
        if right:
            with self._tries_lock:
                self._tries.pop(address, None)
        return right

    def _count_try(self, address: str) -> None:
        now = time.monotonic()
        with self._tries_lock:
            self._tries = {who: tries for who, tries in self._tries.items() if now - tries[1] < 600}
            count, last = self._tries.get(address, (0, 0.0))
            if count >= FREE_TRIES and now - last < WAIT_SECONDS:
                raise TooManyTries()
            # Counted before the answer is known, so that a burst of guesses
            # cannot all slip in at once.
            self._tries[address] = [count + 1, now]

    # A session is its own expiry date, signed.
    def new_session(self) -> str:
        saved = self._read()
        if saved is None:
            raise ValueError("No password has been set")
        expires = str(int(time.time()) + SESSION_SECONDS)
        return f"{expires}.{_sign(saved['key'], 'session ' + expires)}"

    def is_session(self, token: object) -> bool:
        saved = self._read()
        if saved is None or not isinstance(token, str):
            return False
        expires, _, signature = token.partition(".")
        if not (expires.isascii() and expires.isdigit() and signature.isascii()):
            return False
        right = hmac.compare_digest(signature, _sign(saved["key"], "session " + expires))
        return right and int(expires) > time.time()

    # Screens fetch films and timelines from the controller and cannot log in.
    # Each is handed a link that opens one thing for a while.
    def link(self, path: str, **query: str) -> str:
        target = f"{path}?{urlencode({**query, 'until': int(time.time()) + LINK_SECONDS})}"
        return f"{target}&pass={_sign(self._link_key, target)}"

    def is_link(self, target: str) -> bool:
        unsigned, found, signature = target.rpartition("&pass=")
        if not found or not signature.isascii():
            return False
        if not hmac.compare_digest(signature, _sign(self._link_key, unsigned)):
            return False
        until = dict(parse_qsl(urlsplit(unsigned).query)).get("until", "")
        return until.isdigit() and int(until) > time.time()
