"""A small client for Superset's REST API (card 9.3). Standard library only, localhost only.

Logs in with a username from .secrets/superset_logins.env (never printed), keeps the session
cookie and the CSRF token, and sends JSON. Used by scripts/superset_setup.py, bi_check.py and
bi_screens.py.
"""

import http.cookiejar
import json
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGINS = ROOT / ".secrets" / "superset_logins.env"
BASE = "http://127.0.0.1:8089"


class APIError(RuntimeError):
    def __init__(self, status: int, method: str, path: str, body: str) -> None:
        super().__init__(f"{method} {path} -> {status}: {body[:400]}")
        self.status = status


def logins() -> dict[str, str]:
    lines = (x for x in LOGINS.read_text().splitlines() if "=" in x and not x.startswith("#"))
    return {k.lower(): v for k, v in (x.split("=", 1) for x in lines)}


class Superset:
    def __init__(self, username: str, password: str | None = None, base: str = BASE) -> None:
        self.base, self.username = base, username
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        self.token = None
        out = self.call(
            "POST",
            "/api/v1/security/login",
            {
                "username": username,
                "password": password or logins()[username],
                "provider": "db",
                "refresh": True,
            },
        )
        self.token = out["access_token"]
        self.csrf = self.call("GET", "/api/v1/security/csrf_token/")["result"]

    def raw(self, method: str, path: str, body=None) -> tuple[int, bytes]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)  # noqa: S310
        if data is not None:  # a JSON type on a bodiless GET makes Flask answer 400
            req.add_header("Content-Type", "application/json")
        req.add_header("Referer", self.base)
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        if getattr(self, "csrf", None):
            req.add_header("X-CSRFToken", self.csrf)
        try:
            with self.opener.open(req, timeout=120) as r:  # noqa: S310 (fixed localhost URL)
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def call(self, method: str, path: str, body=None):
        status, raw = self.raw(method, path, body)
        if status >= 400:
            raise APIError(status, method, path, raw.decode(errors="replace"))
        return json.loads(raw or b"{}")

    def find(self, resource: str, column: str, value: str) -> list[dict]:
        q = f"(filters:!((col:{column},opr:eq,value:'{value}')),page_size:100)"
        return self.call("GET", f"/api/v1/{resource}/?q={urllib.request.quote(q)}")["result"]
