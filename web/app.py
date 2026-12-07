"""The web chat (card 9.4): log in as a sales agent, ask in English, see the answer and its source.

    make web          (http://127.0.0.1:8088; logins from make web-logins)

The page is a stand-in for the customer's own agent portal. Behind it is the same backend as
`make ask`: one MCP server, the number check, the call log and EXECUTE AS, with channel "web".
The agent comes only from the server-side session, never from what the browser sends.
"""

import json
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from web.auth import SESSION_S, Auth

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).resolve().parent / "static"
USERS_FILE = ROOT / ".secrets" / "web_users.json"
COOKIE = "pp_session"
CSRF_HEADER = "x-pp-chat"  # a cross-site form cannot set a custom header
MAX_BODY = 8192
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
DENIED = JSONResponse({"error": "Wrong username or password."}, status_code=401)


class SecurityHeaders:
    """Adds HEADERS to every response (pure ASGI, so streaming and static files keep working)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {k.lower().encode() for k in HEADERS}
                raw = [(k, v) for k, v in message.get("headers", []) if k.lower() not in names]
                raw += [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]
                message = {**message, "headers": raw}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _json_error(msg: str, status: int) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


async def _body(request: Request) -> dict | None:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return None
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def create_app(users: dict, chat_factory) -> Starlette:
    """`chat_factory` is an async context manager that yields an object with `ask(agent, q)`
    (the real one is mcp_server.chat.open_chat("web"); tests pass a fake)."""
    auth = Auth(users)

    @asynccontextmanager
    async def lifespan(app):
        async with chat_factory() as chat:
            app.state.chat = chat
            yield

    def current(request: Request):
        return auth.session(request.cookies.get(COOKIE))

    def csrf_ok(request: Request) -> bool:
        return request.headers.get(CSRF_HEADER) == "1"

    async def index(request: Request) -> Response:
        return FileResponse(STATIC / "index.html")

    async def login(request: Request) -> Response:
        if not csrf_ok(request):
            return _json_error("Missing header.", 403)
        data = await _body(request)
        if data is None:
            return _json_error("Bad request.", 400)
        token = auth.login(str(data.get("username", "")), str(data.get("password", "")))
        if not token:
            return DENIED
        s = auth.session(token)
        resp = JSONResponse({"name": s.name, "agent": s.agent})
        resp.set_cookie(COOKIE, token, max_age=SESSION_S, httponly=True, samesite="strict",
                        path="/")  # fmt: skip
        return resp

    async def logout(request: Request) -> Response:
        if not csrf_ok(request):
            return _json_error("Missing header.", 403)
        auth.logout(request.cookies.get(COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    async def me(request: Request) -> Response:
        s = current(request)
        if not s:
            return _json_error("Not signed in.", 401)
        return JSONResponse({"name": s.name, "agent": s.agent})

    async def ask(request: Request) -> Response:
        if not csrf_ok(request):
            return _json_error("Missing header.", 403)
        s = current(request)
        if not s:
            return _json_error("Not signed in.", 401)
        data = await _body(request)
        if data is None or not isinstance(data.get("question"), str):
            return _json_error("Bad request.", 400)
        question = data["question"].strip()
        if not question:
            return _json_error("Please type a question.", 400)
        from mcp_server.chat import sources_line  # the same source line as `make ask`

        a = await request.app.state.chat.ask(s.agent, question, s.name)  # the session's agent only
        return JSONResponse(
            {
                "text": a.text,
                "outcome": a.outcome,
                "source": sources_line(a.tool_calls) if a.outcome == "answered" else "",
                "number_check": None if a.number_check is None else bool(a.number_check.ok),
                "seconds": round(a.seconds, 1),
            }
        )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/login", login, methods=["POST"]),
            Route("/api/logout", logout, methods=["POST"]),
            Route("/api/me", me),
            Route("/api/ask", ask, methods=["POST"]),
            Mount("/static", StaticFiles(directory=STATIC), name="static"),
        ],
        lifespan=lifespan,
        middleware=[Middleware(SecurityHeaders)],
    )


def main() -> None:
    import uvicorn

    from mcp_server.chat import NOTICE, open_chat

    if not USERS_FILE.exists():
        raise SystemExit("no web logins yet: run make web-logins first")
    users = json.loads(USERS_FILE.read_text())
    print(NOTICE)
    print(f"web chat for {len(users)} demo agents on http://127.0.0.1:8088 (Ctrl+C to stop)")
    app = create_app(users, lambda: open_chat("web"))
    uvicorn.run(app, host="127.0.0.1", port=8088, log_level="warning")  # localhost only


if __name__ == "__main__":
    main()
