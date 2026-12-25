"""Single-user local credential store; all stored session credentials are digests."""

import fcntl
import hashlib
import ipaddress
import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from app.security.files import SecurityError, private_directory, read_private, write_private


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def local_url(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise SecurityError("local server must be an HTTP(S) loopback origin")
    host = parsed.hostname
    if host != "localhost":
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise SecurityError("local server must use a loopback address")
        except ValueError:
            raise SecurityError("local server must use a loopback address") from None
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise SecurityError("invalid local server port")
    return parsed.scheme + "://" + parsed.netloc.lower()


class LocalAccess:
    def __init__(self, root: Path, *, session_seconds=3600, bootstrap_seconds=30):
        self.root = Path(root)
        self.session_seconds = session_seconds
        self.bootstrap_seconds = bootstrap_seconds

    @contextmanager
    def state(self, initialize=False):
        private_directory(self.root)
        lock_path = self.root / "lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.root / "state.json"
            if not path.exists():
                if not initialize:
                    raise SecurityError("local credential is not initialized; run auth init")
                value = {"token_digest": None, "generation": 0, "bootstraps": {}, "sessions": {}}
            else:
                value = json.loads(read_private(path))
            now = time.time()
            for name in ("sessions", "bootstraps"):
                value[name] = {
                    key: record for key, record in value[name].items() if record["expires"] > now
                }
            yield value
            write_private(path, value)

    def initialize(self, rotate=False):
        with self.state(initialize=True) as state:
            token_path = self.root / "token.json"
            if state["token_digest"] and not rotate:
                token = json.loads(read_private(token_path))["token"]
                if not secrets.compare_digest(digest(token), state["token_digest"]):
                    raise SecurityError(
                        "local credential files are inconsistent; rotate credential"
                    )
                return
            token = "ah_" + secrets.token_urlsafe(32)
            write_private(token_path, {"token": token})
            state.update(
                token_digest=digest(token),
                generation=state["generation"] + 1,
                bootstraps={},
                sessions={},
            )

    def token(self):
        token = json.loads(read_private(self.root / "token.json"))["token"]
        if not self.valid_token(token):
            raise SecurityError("local credential is unavailable or revoked")
        return token

    def valid_token(self, token):
        if not isinstance(token, str) or len(token) > 512:
            return False
        with self.state() as state:
            return bool(state["token_digest"]) and secrets.compare_digest(
                digest(token), state["token_digest"]
            )

    def bootstrap(self):
        token = secrets.token_urlsafe(32)
        with self.state() as state:
            if len(state["bootstraps"]) >= 128:
                raise SecurityError("too many outstanding browser invitations")
            state["bootstraps"][digest(token)] = {"expires": time.time() + self.bootstrap_seconds}
        return token

    def exchange(self, token):
        if not isinstance(token, str) or len(token) > 512:
            raise SecurityError("invalid or expired browser invitation")
        with self.state() as state:
            record = state["bootstraps"].pop(digest(token), None)
            if not record or len(state["sessions"]) >= 128:
                raise SecurityError("invalid or expired browser invitation")
            session = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            state["sessions"][digest(session)] = {
                "expires": time.time() + self.session_seconds,
                "csrf": [digest(csrf)],
            }
        return session, csrf

    def valid_session(self, token, csrf=None):
        if not isinstance(token, str) or len(token) > 512:
            return False
        with self.state() as state:
            record = state["sessions"].get(digest(token))
            return bool(record) and (csrf is None or digest(csrf) in record["csrf"])

    def new_csrf(self, session):
        with self.state() as state:
            record = state["sessions"].get(digest(session))
            if not record:
                raise SecurityError("session is unavailable")
            token = secrets.token_urlsafe(32)
            record["csrf"] = (record["csrf"] + [digest(token)])[-8:]
            return token

    def logout(self, session):
        with self.state() as state:
            state["sessions"].pop(digest(session), None)
