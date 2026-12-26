"""Login for the app itself. This is independent of the Matrix login."""

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

COOKIE = "mce_session"
LIFETIME = 30 * 24 * 3600
MAX_FAILURES = 5
LOCK_SECONDS = 60
PUBLIC_PATHS = {"/login", "/api/login", "/health"}


class Auth:
    def __init__(self, password: str, secret_file: Path):
        self._password = password.encode()
        # The password is part of the key, so changing it ends all sessions.
        self._key = hashlib.sha256(self._load_secret(secret_file) + self._password).digest()
        self._failures: dict[str, tuple[int, float]] = {}

    @staticmethod
    def _load_secret(path: Path) -> bytes:
        try:
            secret = path.read_bytes()
            if len(secret) >= 32:
                return secret
        except FileNotFoundError:
            pass
        secret = secrets.token_bytes(32)
        path.unlink(missing_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(secret)
        return secret

    def _sign(self, expires: str) -> str:
        return hmac.new(self._key, expires.encode(), hashlib.sha256).hexdigest()

    def new_cookie(self) -> str:
        expires = str(int(time.time()) + LIFETIME)
        return f"{expires}.{self._sign(expires)}"

    def valid(self, cookie: str | None) -> bool:
        expires, _, signature = (cookie or "").partition(".")
        if not hmac.compare_digest(self._sign(expires).encode(), signature.encode()):
            return False
        return int(expires) > time.time()

    def locked(self, address: str) -> bool:
        count, since = self._failures.get(address, (0, 0.0))
        if time.monotonic() - since > LOCK_SECONDS:
            self._failures.pop(address, None)
            return False
        return count >= MAX_FAILURES

    def check_password(self, address: str, password) -> bool:
        if isinstance(password, str) and hmac.compare_digest(password.encode(), self._password):
            self._failures.pop(address, None)
            return True
        self._failures[address] = (self._failures.get(address, (0, 0.0))[0] + 1, time.monotonic())
        return False


def same_origin(request: HTTPConnection, public_url: str) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return request.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
    if public_url and origin == public_url:
        return True
    return urlsplit(origin).netloc == request.headers.get("host")


class AuthMiddleware:
    """Denies by default. Only PUBLIC_PATHS are reachable without a login."""

    def __init__(self, app, auth: Auth, public_url: str = ""):
        self.app, self.auth, self.public_url = app, auth, public_url

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return
        request = HTTPConnection(scope)
        path = scope["path"]
        response = None
        if scope["method"] not in ("GET", "HEAD", "OPTIONS") and not same_origin(request, self.public_url):
            response = JSONResponse({"detail": "Anfrage von einer fremden Seite abgelehnt"}, 403)
        elif path not in PUBLIC_PATHS and not self.auth.valid(request.cookies.get(COOKIE)):
            if path.startswith(("/api", "/exports")):
                response = JSONResponse({"detail": "Bitte zuerst anmelden"}, 401)
            else:
                response = RedirectResponse("/login", 303)
        await (response or self.app)(scope, receive, send)
