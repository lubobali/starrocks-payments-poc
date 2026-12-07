"""Login, lockout and sessions for the web chat (card 9.4). Standard library only.

- Passwords: scrypt (hashlib), a random salt per user, compared in constant time. An unknown
  user costs the same scrypt as a known one, so the answer and its timing say nothing about which
  usernames exist.
- Lockout: 5 failed logins for one username within 60 s lock that username for 60 s.
- Sessions: a random token kept in server memory, 8 hours. The agent comes only from here.
"""

import base64
import hashlib
import hmac
import secrets
import time
from collections import deque
from dataclasses import dataclass

SCRYPT = {"n": 2**14, "r": 8, "p": 1}  # about 50 ms; the OWASP minimum for scrypt
MAX_FAILURES, WINDOW_S, LOCK_S = 5, 60, 60
SESSION_S = 8 * 3600
_DUMMY = {"salt": base64.b64encode(b"\0" * 16).decode(), "hash": "", **SCRYPT}


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)


def hash_password(password: str) -> dict:
    salt = secrets.token_bytes(16)
    return {
        "salt": base64.b64encode(salt).decode(),
        "hash": base64.b64encode(_scrypt(password, salt, **SCRYPT)).decode(),
        **SCRYPT,
    }


def check_password(password: str, record: dict | None) -> bool:
    rec = record or _DUMMY
    got = _scrypt(password, base64.b64decode(rec["salt"]), rec["n"], rec["r"], rec["p"])
    return record is not None and hmac.compare_digest(got, base64.b64decode(rec["hash"]))


@dataclass
class Session:
    username: str
    agent: str
    name: str
    expires: float


class Auth:
    def __init__(self, users: dict, clock=time.monotonic) -> None:
        self.users, self.clock = users, clock
        self.sessions: dict[str, Session] = {}
        self.failures: dict[str, deque] = {}
        self.locked_until: dict[str, float] = {}

    def locked(self, username: str) -> bool:
        return self.locked_until.get(username, 0) > self.clock()

    def prune(self) -> None:
        """Drop ended sessions, old failures and ended locks, so junk logins can't grow memory."""
        now = self.clock()
        for t in [t for t, s in self.sessions.items() if s.expires <= now]:
            del self.sessions[t]
        for u in [u for u, q in self.failures.items() if not q or q[-1] <= now - WINDOW_S]:
            del self.failures[u]
        for u in [u for u, until in self.locked_until.items() if until <= now]:
            del self.locked_until[u]

    def login(self, username: str, password: str) -> str | None:
        """A session token, or None. Same None for a wrong password, an unknown user or a lock."""
        self.prune()
        username = (username or "").strip().lower()[:64]
        record = self.users.get(username)
        ok = check_password(password or "", record)  # always runs, also when locked
        if self.locked(username):
            return None
        if not ok:
            now = self.clock()
            q = self.failures.setdefault(username, deque())
            q.append(now)
            while q and q[0] <= now - WINDOW_S:
                q.popleft()
            if len(q) >= MAX_FAILURES:
                self.locked_until[username] = now + LOCK_S
                q.clear()
            return None
        self.failures.pop(username, None)
        token = secrets.token_urlsafe(32)
        self.sessions[token] = Session(
            username, record["agent"], record["name"], self.clock() + SESSION_S
        )
        return token

    def session(self, token: str | None) -> Session | None:
        s = self.sessions.get(token or "")
        if s and s.expires <= self.clock():
            self.sessions.pop(token, None)
            return None
        return s

    def logout(self, token: str | None) -> None:
        self.sessions.pop(token or "", None)
