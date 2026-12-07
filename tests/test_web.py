"""Web chat (card 9.4): login, lockout, sessions, headers. A fake chat: no cluster, no API."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from starlette.testclient import TestClient

from web import auth as auth_mod
from web.app import COOKIE, create_app
from web.auth import Auth, check_password, hash_password

H = {"X-PP-Chat": "1"}


@dataclass
class FakeAnswer:
    text: str
    outcome: str = "answered"
    tool_calls: list = field(default_factory=list)
    number_check: object = None
    seconds: float = 1.23


class FakeChat:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.names: list[str | None] = []

    async def ask(self, agent: str, question: str, agent_name: str | None = None) -> FakeAnswer:
        self.asked.append((agent, question))
        self.names.append(agent_name)
        call = {"result": {"rows": [], "tool": "get_my_earnings",
                           "arguments": {"month": "2026-11"},
                           "source": "pp_secure.sv_my_earnings"}}  # fmt: skip
        return FakeAnswer(f"answer for {agent}", tool_calls=[call])


@pytest.fixture(scope="module")
def users():
    return {
        "sofia": {"agent": "agent_0054", "name": "Sofia Okafor", **hash_password("right-pw-1")},
        "zoe": {"agent": "agent_0121", "name": "Zoe Lin", **hash_password("right-pw-2")},
    }


@pytest.fixture
def app_chat(users):
    chat = FakeChat()

    @asynccontextmanager
    async def factory():
        yield chat

    with TestClient(create_app(users, factory)) as client:
        yield client, chat


def login(client, username, password):
    return client.post("/api/login", json={"username": username, "password": password}, headers=H)


def test_password_hash_roundtrip():
    rec = hash_password("s3cret")
    assert "s3cret" not in str(rec)
    assert check_password("s3cret", rec)
    assert not check_password("wrong", rec)
    assert not check_password("s3cret", None)


def test_page_and_static_load_with_security_headers(app_chat):
    client, _ = app_chat
    for path in ("/", "/static/app.js", "/static/style.css"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert "unsafe-inline" not in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["x-content-type-options"] == "nosniff"


def test_page_never_uses_innerhtml():
    from web.app import STATIC

    js = (STATIC / "app.js").read_text()
    code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code
    assert "document.write" not in code and "eval(" not in code


def test_ask_without_session_is_401(app_chat):
    client, chat = app_chat
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/ask", json={"question": "hi"}, headers=H).status_code == 401
    assert chat.asked == []


def test_wrong_password_and_unknown_user_look_the_same(app_chat):
    client, _ = app_chat
    a = login(client, "sofia", "nope")
    b = login(client, "nobody", "nope")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()
    assert COOKIE not in a.cookies and COOKIE not in b.cookies


def test_login_sets_strict_httponly_cookie(app_chat):
    client, _ = app_chat
    r = login(client, "Sofia ", "right-pw-1")  # username is trimmed and case-insensitive
    assert r.status_code == 200
    assert r.json() == {"name": "Sofia Okafor", "agent": "agent_0054"}
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert "right-pw-1" not in r.text


def test_agent_comes_from_session_not_request(app_chat):
    client, chat = app_chat
    login(client, "zoe", "right-pw-2")
    r = client.post(
        "/api/ask",
        json={"question": "what did I earn?", "agent": "agent_0054", "agent_user": "agent_0054"},
        headers={**H, "X-Agent": "agent_0054"},
    )
    assert r.status_code == 200
    assert chat.asked == [("agent_0121", "what did I earn?")]
    assert chat.names == ["Zoe Lin"]  # the session's display name goes to the AI, too
    body = r.json()
    assert body["text"] == "answer for agent_0121"
    assert body["source"].startswith("Source: get_my_earnings (month 2026-11)")


def test_post_without_custom_header_is_refused(app_chat):
    client, chat = app_chat
    assert client.post("/api/login", json={"username": "sofia", "password": "right-pw-1"}
                       ).status_code == 403  # fmt: skip
    login(client, "sofia", "right-pw-1")
    assert client.post("/api/ask", json={"question": "hi"}).status_code == 403
    assert client.post("/api/logout").status_code == 403
    assert chat.asked == []


def test_logout_ends_session(app_chat):
    client, _ = app_chat
    login(client, "sofia", "right-pw-1")
    token = client.cookies.get(COOKIE)
    assert client.get("/api/me").status_code == 200
    assert client.post("/api/logout", headers=H).status_code == 200
    client.cookies.set(COOKIE, token)  # a copied old cookie no longer works
    assert client.get("/api/me").status_code == 401


def test_bad_bodies(app_chat):
    client, chat = app_chat
    login(client, "sofia", "right-pw-1")
    assert client.post("/api/ask", content=b"not json", headers=H).status_code == 400
    assert client.post("/api/ask", json={"question": 5}, headers=H).status_code == 400
    assert client.post("/api/ask", json={"question": "   "}, headers=H).status_code == 400
    assert client.post("/api/ask", json={"question": "x" * 9000}, headers=H).status_code == 400
    assert chat.asked == []


def test_lockout_after_five_failures(users):
    now = [1000.0]
    a = Auth(users, clock=lambda: now[0])
    for _ in range(auth_mod.MAX_FAILURES):
        assert a.login("sofia", "wrong") is None
    assert a.locked("sofia")
    assert a.login("sofia", "right-pw-1") is None  # locked: even the right password fails
    assert a.login("zoe", "right-pw-2")  # other users are not affected
    now[0] += auth_mod.LOCK_S + 1
    assert a.login("sofia", "right-pw-1")


def test_failures_outside_window_do_not_lock(users):
    now = [1000.0]
    a = Auth(users, clock=lambda: now[0])
    for _ in range(auth_mod.MAX_FAILURES - 1):
        a.login("sofia", "wrong")
    now[0] += auth_mod.WINDOW_S + 1
    a.login("sofia", "wrong")
    assert not a.locked("sofia")


def test_session_expires(users):
    now = [1000.0]
    a = Auth(users, clock=lambda: now[0])
    token = a.login("sofia", "right-pw-1")
    assert a.session(token).agent == "agent_0054"
    now[0] += auth_mod.SESSION_S + 1
    assert a.session(token) is None
    assert a.session("made-up-token") is None


def test_prune_drops_old_state(users):
    now = [1000.0]
    a = Auth(users, clock=lambda: now[0])
    token = a.login("sofia", "right-pw-1")
    for i in range(50):
        a.login(f"junk{i}", "x")
    for _ in range(auth_mod.MAX_FAILURES):
        a.login("zoe", "wrong")
    assert len(a.failures) == 51 and a.locked("zoe")  # 50 junk names + zoe (emptied by the lock)
    now[0] += auth_mod.SESSION_S + 1
    a.prune()
    assert a.failures == {} and a.locked_until == {} and token not in a.sessions
