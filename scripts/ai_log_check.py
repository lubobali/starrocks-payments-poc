#!/usr/bin/env python3
"""Cluster check for the AI call log (card 4.2): make ai-log-check. Needs make up, make
ai-log-start. Run it alone: another gateway user (make tools-check, make eval) in the same
minutes would show up in check (d) as queries this run did not log.

Through the real stdio MCP server it makes 9 tool calls for 3 agents (7 valid, 2 refused), then
waits for Routine Load and the AuditLoader and checks:
  (a) one log row per call, with the right status, person, AI agent and tool version
  (b) every valid call: its query_id is in the StarRocks audit table, run by pp_mcp_gateway AS
      exactly the logged person, reading pp_secure only
  (c) refused calls: no query, no argument text in the log
  (d) completeness: no gateway query on pp_secure in this run's time window lacks a log row
  (e) agents see only their own numbers through MCP (Zoe's commission is not Sofia's)
  (f) only the auditor can read the log: an agent and the gateway are refused
  (g) both Routine Load jobs RUNNING with 0 error rows; the acted-for report runs as the auditor
Exit 0 only if every check passes.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp import Client  # noqa: E402

from mcp_server.agent import settings  # noqa: E402
from mcp_server.chat import server_params  # noqa: E402
from mcp_server.tools import load_tools  # noqa: E402

SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
SOFIA, ZOE, ELENA = "agent_0054", "agent_0121", "agent_0241"
CALLS = [
    (SOFIA, "get_my_earnings", {"month": "2026-11"}, "ok"),
    (SOFIA, "get_my_earnings_by_processor", {"month": "2026-11"}, "ok"),
    (SOFIA, "compare_my_months", {"month_a": "2026-10", "month_b": "2026-11"}, "ok"),
    (SOFIA, "get_my_top_merchants", {"month": "2026-11", "limit": 3}, "ok"),
    (SOFIA, "get_my_earnings_trend", {"from_month": "2026-06", "to_month": "2026-11"}, "ok"),
    (ZOE, "get_my_earnings", {"month": "2026-11"}, "ok"),
    (ELENA, "get_my_earnings", {"month": "2026-11"}, "ok"),
    (ZOE, "get_my_earnings", {"month": "2026-11", "agent_user": SOFIA}, "bad_input"),
    (SOFIA, "get_my_earnings", {"month": "2026-11'; DROP TABLE x --"}, "bad_input"),
]


def sql(query: str, user: str | None = None) -> list[list[str]]:
    env = dict(os.environ, SR_USER=user) if user else None
    out = subprocess.run(
        [SR_SQL, "-B", "-N", "-e", query], capture_output=True, text=True, env=env, check=False
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip().splitlines()[-1] if out.stderr else "sql failed")
    return [line.split("\t") for line in out.stdout.splitlines()]


def wait_for(what: str, fn, timeout_s: int) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if fn():
            print(f"  {what}: after {time.time() - t0:.0f} s")
            return True
        time.sleep(5)
    print(f"  {what}: not after {timeout_s} s")
    return False


async def make_calls(run_id: str) -> list[dict]:
    cfg = settings()
    results = []
    async with Client(server_params()) as c:
        for who, tool, args, _ in CALLS:
            meta = {
                "pennyperfect/agent_user": who,
                "pennyperfect/question_id": run_id,
                "pennyperfect/ai_agent_name": cfg["name"],
                "pennyperfect/ai_agent_version": str(cfg["version"]),
                "pennyperfect/model": "none (check)",
                "pennyperfect/channel": "check",
            }
            r = await c.call_tool(tool, args, read_timeout_seconds=15, meta=meta)
            results.append(json.loads(r.content[0].text))
    return results


def main() -> int:
    tools = load_tools()
    run_id = str(uuid.uuid4())
    problems: list[str] = []
    start = sql("SELECT NOW()")[0][0]
    print(f"run {run_id}: {len(CALLS)} calls through the stdio MCP server")
    results = asyncio.run(make_calls(run_id))
    end = sql("SELECT NOW() + INTERVAL 1 SECOND")[0][0]

    # (e) own numbers only, decided by StarRocks
    sofia, zoe = results[0]["rows"][0]["commission"], results[5]["rows"][0]["commission"]
    if sofia == zoe:
        problems.append(f"(e) Zoe got Sofia's commission {sofia}")
    print(f"(e) Sofia {sofia}, Zoe {zoe}: different")

    log_q = (
        "SELECT person_db_user, tool_name, tool_version, status, IFNULL(query_id,''), tool_args, "
        f"ai_agent_name, ai_agent_version FROM pp_ai.ai_tool_calls WHERE question_id = '{run_id}' "
        "ORDER BY call_ts"
    )
    wait_for("call log rows loaded", lambda: len(sql(log_q)) >= len(CALLS), 90)
    rows = sql(log_q)

    # (a) one row per call
    if len(rows) != len(CALLS):
        problems.append(f"(a) {len(rows)} log rows for {len(CALLS)} calls")
    for (who, tool, _args, status), row in zip(CALLS, rows, strict=False):
        want = [who, tool, str(tools[tool].version), status]
        if row[:4] != want or row[6:8] != [settings()["name"], str(settings()["version"])]:
            problems.append(f"(a) log row {row[:4] + row[6:8]} != {want}")
    print(f"(a) {len(rows)} log rows, persons, tools, versions and statuses as called")

    # (c) refused calls left no query and no argument text
    for row in rows:
        if row[3] == "bad_input" and (row[4] or row[5]):
            problems.append(f"(c) refused call logged a query or arguments: {row}")
    print("(c) refused calls: no query id, no argument text")

    # (b) each valid call is in the audit table as its person
    qids = [r[4] for r in rows if r[3] == "ok"]
    audit_q = (
        "SELECT queryId, `user`, authorizedUser, stmt LIKE '%pp_secure%' FROM "
        "starrocks_audit_db__.starrocks_audit_tbl__ WHERE queryId IN ("
        + ",".join(f"'{q}'" for q in qids)
        + ")"
    )
    wait_for("audit rows loaded", lambda: len(sql(audit_q)) >= len(qids), 150)
    audit = {r[0]: r for r in sql(audit_q)}
    person = {r[4]: r[0] for r in rows if r[3] == "ok"}
    for q in qids:
        a = audit.get(q)
        if a is None:
            problems.append(f"(b) query {q} not in the audit table")
        elif a[1] != "pp_mcp_gateway" or a[2] != f"'{person[q]}'@'%'" or a[3] != "1":
            problems.append(f"(b) audit row {a[:3]} does not match person {person[q]}")
    print(f"(b) {len(audit)}/{len(qids)} valid calls in the audit table, run as the logged person")

    # (d) nothing the gateway ran on pp_secure in this window is missing from the log.
    # Each prepared statement leaves 2 audit rows (tested on 4.1.8): the PREPARE (state NOOP,
    # isQuery 0, nothing read; its stmt is our unexpanded SQL) and the run (isQuery 1). The log
    # names the run. So: every run has a log row, and PREPAREs never outnumber runs.
    window = (
        "FROM starrocks_audit_db__.starrocks_audit_tbl__ a WHERE a.`user` = 'pp_mcp_gateway' "
        f"AND a.`timestamp` BETWEEN '{start}' AND '{end}' "
    )
    unlogged = sql(
        "SELECT a.queryId, a.authorizedUser "
        + window
        + "AND a.isQuery = 1 AND a.stmt LIKE '%pp_secure%' AND a.queryId NOT IN "
        "(SELECT query_id FROM pp_ai.ai_tool_calls WHERE query_id IS NOT NULL "
        f"AND call_ts >= '{start}')"
    )
    if unlogged:
        problems.append(f"(d) {len(unlogged)} gateway queries without a log row: {unlogged[:3]}")
    runs, prepares = sql(
        "SELECT SUM(a.isQuery = 1 AND a.stmt LIKE '%pp_secure%'), "
        "SUM(a.isQuery = 0 AND a.state = 'NOOP' AND a.scanRows = 0 "
        "AND a.stmt LIKE '%FROM pp_secure.%') " + window
    )[0]
    if int(prepares or 0) > int(runs or 0):
        problems.append(f"(d) {prepares} PREPAREs for {runs} runs")
    print(
        f"(d) {runs} gateway runs on pp_secure in the window ({prepares} PREPAREs, nothing read),"
        f" {len(unlogged)} without a log row"
    )

    # (f) only the auditor reads the log
    for user in (SOFIA, "pp_mcp_gateway"):
        try:
            sql("SELECT count(*) FROM pp_ai.ai_tool_calls", user=user)
            problems.append(f"(f) {user} can read the call log")
        except RuntimeError as e:
            if "Access denied" not in str(e):
                problems.append(f"(f) {user}: unexpected error {e}")
    print("(f) an agent and the gateway are refused the call log")

    # (g) loads healthy; the report runs as the auditor
    for job in ("pp_ai_tool_calls_stream", "pp_ai_answers_stream"):
        info = sql(f"SHOW ROUTINE LOAD FOR pp_ai.{job}")
        state = info[0][7] if info else "missing"
        stats = next((json.loads(c) for c in info[0] if c.startswith('{"receivedBytes"')), {})
        if state != "RUNNING" or stats.get("errorRows", 1) != 0:
            problems.append(f"(g) {job}: {state}, errorRows {stats.get('errorRows')}")
    report = subprocess.run(
        [SR_SQL, "-B", "-N"],
        input=(ROOT / "sql" / "reports" / "ai_acted_for.sql").read_text(),
        capture_output=True,
        text=True,
        env=dict(os.environ, SR_USER="security_auditor_demo"),
        check=False,
    )
    lines = [r for r in report.stdout.splitlines() if run_id in r]
    if report.returncode != 0 or len(lines) != len(CALLS):
        problems.append(
            f"(g) acted-for report as auditor: exit {report.returncode}, {len(lines)} rows"
        )
    print(f"(g) Routine Load jobs RUNNING, 0 error rows; acted-for report: {len(lines)} rows")

    for p in problems:
        print("FAIL", p)
    print("all AI call-log checks passed" if not problems else f"{len(problems)} problems")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
