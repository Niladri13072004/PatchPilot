"""Hosted judge access and per-visitor session identities."""

from collections import deque
from hashlib import sha256
from hmac import compare_digest, digest
import re
from threading import Lock
from time import monotonic, time
from uuid import uuid4

from .intake_store import IntakeError


COOKIE_NAME = "patchpilot_visitor"
VISITOR_TTL = 12 * 60 * 60
COOKIE = re.compile(r"([a-f0-9]{32})\.([0-9]{1,12})\.([a-f0-9]{64})")


class JudgeAccess:
    def __init__(self, passphrase: str, signing_key: str):
        self.passphrase = sha256(passphrase.encode()).digest()
        self.key = signing_key.encode()
        self.configured = len(passphrase) >= 24 and len(self.key) >= 32 and passphrase != signing_key
        self.login_window: deque[float] = deque()
        self.preflight_window: deque[float] = deque()
        self.lock = Lock()

    def limit(self, window: deque[float], limit: int) -> None:
        with self.lock:
            now = monotonic()
            while window and window[0] <= now - 60:
                window.popleft()
            if len(window) >= limit:
                raise IntakeError(429, "REQUEST_RATE_LIMITED", "Try again in a minute")
            window.append(now)

    def sign_in(self, supplied: str) -> str:
        if not self.configured:
            raise IntakeError(503, "JUDGE_GATE_UNAVAILABLE", "Hosted access has not been configured")
        self.limit(self.login_window, 30)
        if not compare_digest(self.passphrase, sha256(supplied.encode()).digest()):
            raise IntakeError(401, "INVALID_JUDGE_CODE", "The judge access code is invalid")
        data = f"{uuid4().hex}.{int(time()) + VISITOR_TTL}"
        return f"{data}.{digest(self.key, data.encode(), 'sha256').hex()}"

    def principal(self, value: str) -> str | None:
        if not self.configured or (match := COOKIE.fullmatch(value)) is None:
            return None
        visitor, expires, signature = match.groups()
        expected = digest(self.key, f"{visitor}.{expires}".encode(), "sha256").hex()
        if int(expires) <= time() or not compare_digest(signature, expected):
            return None
        return visitor
