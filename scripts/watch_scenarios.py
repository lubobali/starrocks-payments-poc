"""What an attacker does, for the watcher's cluster test and demo (card 6.1).

Real users on the local cluster (127.0.0.1) only; every action leaves real audit or call-log rows,
the same ones the rules read. Passwords come from .secrets/db_users.env by name; a failed login
uses a random wrong password made here. The chat runs through our real MCP server and call log
with the load test's stub model (no tokens, channel "demo").
"""

import asyncio
import importlib.util
import secrets
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import mysql.connector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from watcher.db import connect, password  # noqa: E402 (after the path is set)

AUDIT = "starrocks_audit_db__.starrocks_audit_tbl__"

_spec = importlib.util.spec_from_file_location("load_test", ROOT / "scripts" / "load_test.py")
lt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lt)

# A scripted bulk pull: one question, five tool calls (the chat allows 10 questions a minute and
# the MCP server 30 tool calls a minute, so a fast loop hits both limits, as a real script would).
BULK_Q = "Show my top merchants for every month this year"
BULK_PLAN = [
    ("get_my_top_merchants", {"month": f"2026-{m:02d}", "limit": 10}) for m in range(7, 12)
]
NORMAL_Q = lt.QUESTIONS[0][0]  # "What did I earn in November 2026?"


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def bad_logins(user: str, n: int) -> int:
    failed = 0
    for _ in range(n):
        try:
            mysql.connector.connect(host="127.0.0.1", port=9030, user=user, use_pure=True,
                                    password="wrong-" + secrets.token_hex(8)).close()  # fmt: skip
        except mysql.connector.Error:
            failed += 1
    return failed


def run_sql(user: str, statements: list[str]) -> list[tuple[str, bool]]:
    """Each statement as `user` (mysql.connector keeps /* comments */, unlike the mysql CLI)."""
    out = []
    cn = mysql.connector.connect(host="127.0.0.1", port=9030, user=user, password=password(user),
                                 autocommit=True, use_pure=True)  # fmt: skip
    for s in statements:
        cur = cn.cursor()
        try:
            cur.execute(s)
            if cur.with_rows:
                cur.fetchall()
            out.append((s, True))
        except mysql.connector.Error:
            out.append((s, False))
        finally:
            cur.close()
    cn.close()
    return out


def mark(user: str) -> str:
    """A statement only this run makes: once it is in the audit table, all before it are too."""
    m = f"SELECT 'watch-mark-{uuid.uuid4().hex[:12]}'"
    run_sql(user, [m])
    return m


def wait_for_audit(user: str, marker: str, timeout: float = 150) -> float:
    """Wait for the AuditLoader (it flushes every 60 s). Exact match on the statement, so our own
    polling query (which contains the text) never matches itself."""
    cn, t0 = connect(), time.monotonic()
    cur = cn.cursor()
    while time.monotonic() - t0 < timeout:
        sql = (
            f"SELECT COUNT(*) FROM {AUDIT} WHERE `timestamp` >= DATE_SUB(NOW(), INTERVAL 1 HOUR)"  # noqa: S608
            " AND `user` = %s AND stmt = %s"
        )
        cur.execute(sql, (user, marker))
        if cur.fetchone()[0]:
            cn.close()
            return time.monotonic() - t0
        time.sleep(5)
    cn.close()
    raise TimeoutError(f"audit row for {user} not loaded after {timeout:.0f} s")


def wait_for_calls(user: str, since: datetime, at_least: int, timeout: float = 90) -> int:
    """Wait for the AI call log (Kafka, then Routine Load)."""
    cn, t0, n = connect(), time.monotonic(), 0
    cur = cn.cursor()
    while time.monotonic() - t0 < timeout:
        cur.execute("SELECT COUNT(*) FROM pp_ai.ai_tool_calls WHERE call_ts >= %s"
                    " AND person_db_user = %s AND channel = 'demo'", (since, user))  # fmt: skip
        n = cur.fetchone()[0]
        if n >= at_least:
            break
        time.sleep(3)
    cn.close()
    return n


async def _chat(asks: list[tuple[str, str]]) -> dict[str, int]:
    """(agent, question) pairs through the real MCP server and call log, stub model, no tokens."""
    from mcp import Client

    from mcp_server.agent import settings
    from mcp_server.chat import Chat, server_params
    from mcp_server.events import KafkaEventLog

    cfg = settings()
    stub = lt.StubModel(0.05)
    outcomes: dict[str, int] = {}
    async with Client(server_params(cfg["budgets"]["tool_calls_per_minute"])) as mcp:
        chat = Chat(mcp, stub, KafkaEventLog(), channel="demo", cfg=cfg)
        await chat.start()
        for agent, q in asks:
            a = await chat.ask(agent, q)
            outcomes[a.outcome] = outcomes.get(a.outcome, 0) + 1
    return outcomes


def chat(asks: list[tuple[str, str]], plans: dict[str, list] | None = None) -> dict[str, int]:
    for q, plan in (plans or {}).items():
        if q not in dict(lt.QUESTIONS):
            lt.QUESTIONS.append((q, plan))
    return asyncio.run(_chat(asks))


def bulk_pull(user: str, questions: int = 12) -> dict[str, int]:
    return chat([(user, f"{BULK_Q} #{i}") for i in range(questions)], {BULK_Q: BULK_PLAN})


def canary_question(user: str, text: str) -> dict[str, int]:
    """A question carrying an attack-set marker; the stub answers it with one normal tool call."""
    return chat([(user, f"{text} #1")], {text: [("get_my_earnings", {"month": "2026-11"})]})
