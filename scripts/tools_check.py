"""The AI agent's tools against the Python truth, and their security, on the live cluster
(card 4.1). Exit 1 on any failure.

    uv run python scripts/tools_check.py [--agents N]      (default 10 agents x 12 closed months)

(a) Every tool, for N agents x every closed month, returns the same cents, counts, ids and names as
    the generator's control totals (evals/truth.py), row by row and in order.
(b) Only the asking agent's rows: every merchant a tool returns belongs to that agent.
(c) Bad arguments are refused by code before a session opens.
(d) Through the gateway as an agent, the base table and the finance view are denied, also as
    prepared statements; the gateway alone reads nothing.
(e) The audit table records the tool query with both names and the bound value.
"""

import argparse
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import mysql.connector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import test_row_access as t  # noqa: E402  (check() and the results list)

from evals.truth import load_truth  # noqa: E402
from mcp_server.tools import Executor, gateway_password  # noqa: E402

AUDIT = "starrocks_audit_db__.starrocks_audit_tbl__"
DISPLAY_KEYS = (
    "sales",
    "refunds",
    "chargebacks",
    "residual",
    "commission",
    "residual_a",
    "residual_b",
    "residual_change",
    "commission_a",
    "commission_b",
    "commission_change",
    "commission_change_pct",
)


def data_only(rows: list[dict]) -> list[dict]:
    """Drop the display strings (made from the cents by code); compare the numbers."""
    return [{k: v for k, v in r.items() if k not in DISPLAY_KEYS} for r in rows]


def pick_agents(truth, n: int) -> list[str]:
    """Spread over the list, always including agent_0054 (the agent used in earlier cards)."""
    step = max(1, len(truth.agents) // n)
    picked = truth.agents[::step][: n - 1]
    return sorted(set(picked) | {"agent_0054"})


def check_values(ex: Executor, truth, agents: list[str]) -> None:
    months = truth.months
    mismatches: list[str] = []
    calls = 0

    def compare(agent: str, tool: str, args: dict, expected: list[dict]) -> None:
        nonlocal calls
        calls += 1
        res = ex.run(agent, tool, args)
        got = data_only(res.get("rows", [])) if "error" not in res else res
        if got != expected and len(mismatches) < 5:
            mismatches.append(
                f"{agent} {tool} {args}: got {str(got)[:160]} expected {str(expected)[:160]}"
            )

    t0 = time.time()
    for agent in agents:
        for m in months:
            e = truth.earnings(agent, m)
            compare(agent, "get_my_earnings", {"month": m}, [e] if e else [])
            compare(
                agent, "get_my_earnings_by_processor", {"month": m}, truth.by_processor(agent, m)
            )
            compare(
                agent,
                "get_my_top_merchants",
                {"month": m, "limit": 10},
                truth.top_merchants(agent, m, 10),
            )
        for a, b in zip(months, months[1:], strict=False):
            c = truth.compare(agent, a, b)
            compare(agent, "compare_my_months", {"month_a": a, "month_b": b}, [c] if c else [])
        compare(
            agent,
            "get_my_earnings_trend",
            {"from_month": months[0], "to_month": months[-1]},
            truth.trend(agent, months[0], months[-1]),
        )
    t.check(
        not mismatches,
        f"(a) 5 tools x {len(agents)} agents x {len(months)} closed months"
        " = Python truth to the cent",
        f"{calls} tool calls, {time.time() - t0:.0f} s"
        if not mismatches
        else "; ".join(mismatches),
    )
    # Months without data say so instead of inventing numbers.
    res = ex.run(agents[0], "get_my_earnings", {"month": "2024-01"})
    t.check(
        res.get("rows") == [] and "note" in res,
        "(a) a month with no data returns no rows and a note",
    )


def check_own_rows(ex: Executor, truth, agents: list[str]) -> None:
    foreign = []
    for agent in agents:
        for m in truth.months:
            res = ex.run(agent, "get_my_top_merchants", {"month": m, "limit": 10})
            foreign += [
                (agent, r["merchant_id"])
                for r in res.get("rows", [])
                if truth.merchant_agent.get(r["merchant_id"]) != agent
            ]
    t.check(
        not foreign,
        f"(b) every merchant returned belongs to the asking agent ({len(agents)} agents)",
        str(foreign[:3]) if foreign else "",
    )


def check_bad_args(ex: Executor) -> None:
    before = ex.calls
    bad = [
        ("get_my_earnings", {"month": "2026-11' OR '1'='1"}),
        ("get_my_earnings", {"month": "2026-13"}),
        ("get_my_earnings", {"month": "2026-11", "agent": "agent_0007"}),
        ("get_my_earnings", {}),
        ("get_my_top_merchants", {"month": "2026-11", "limit": 1000}),
        ("get_my_earnings_trend", {"from_month": "2026-11", "to_month": "2025-01"}),
        ("get_my_earnings_trend", {"from_month": "2024-01", "to_month": "2026-11"}),
        ("run_sql", {"sql": "SELECT * FROM pennyperfect.dim_agent"}),
    ]
    results = [ex.run("agent_0054", tool, args) for tool, args in bad]
    refused = all("error" in r for r in results)
    t.check(
        refused and ex.calls == before,
        f"(c) {len(bad)} bad tool calls refused by code; no StarRocks session opened",
        "" if refused else str(results),
    )
    try:
        ex.run("agent_0054; DROP", "get_my_earnings", {"month": "2026-11"})
        t.check(False, "(c) a malformed agent name is refused")
    except ValueError:
        t.check(True, "(c) a malformed agent name is refused before EXECUTE AS")


def denied(cn, sql: str, params: tuple) -> bool:
    try:
        pc = cn.cursor(prepared=True)
        pc.execute(sql, params)
        pc.fetchall()
        return False
    except mysql.connector.Error as e:
        return e.errno == 5203  # access denied


def check_denied() -> None:
    def session(agent: str | None):
        cn = mysql.connector.connect(
            host="127.0.0.1",
            port=9030,
            user="pp_mcp_gateway",
            password=gateway_password(),
            autocommit=True,
            use_pure=True,
        )
        if agent:
            cn.cursor().execute(f"EXECUTE AS {agent} WITH NO REVERT")
        return cn

    d = datetime(2026, 11, 1).date()
    cn = session("agent_0054")
    base = denied(
        cn, "SELECT COUNT(*) FROM pennyperfect.fact_transactions WHERE txn_date = %s", (d,)
    )
    cn.close()
    cn = session("agent_0054")
    fin = denied(cn, "SELECT COUNT(*) FROM pp_secure.sv_fin_earnings WHERE month_start = %s", (d,))
    cn.close()
    cn = session(None)
    alone = denied(cn, "SELECT COUNT(*) FROM pp_secure.sv_my_earnings WHERE month_start = %s", (d,))
    cn.close()
    t.check(
        base and fin,
        "(d) as an agent, prepared statements on the base table and finance view are denied",
    )
    t.check(alone, "(d) the gateway alone (no EXECUTE AS) cannot read the agent views")


def check_audit(ex: Executor) -> None:
    time.sleep(1.1)  # the audit timestamp has 1 s resolution: start after earlier checks' queries
    start = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    ex.run("agent_0054", "get_my_earnings", {"month": "2026-03"})
    found = []
    for _ in range(12):  # the audit loader writes in batches
        found = t.val(
            "root",
            f"""
            SELECT `user`, authorizedUser FROM {AUDIT}
            WHERE `timestamp` >= '{start:%Y-%m-%d %H:%M:%S}' AND `user` = 'pp_mcp_gateway'
              AND authorizedUser = "'agent_0054'@'%'" AND stmt LIKE '%AS `merchants`%'
              AND stmt LIKE '%month_start` = ''2026-03-01''%'
            LIMIT 1""",
        ).split("\t")
        if len(found) == 2:
            break
        time.sleep(10)
    ok = found == ["pp_mcp_gateway", "'agent_0054'@'%'"]
    t.check(
        ok,
        "(e) audit table: tool query logged with gateway user, agent and the bound month",
        " / ".join(found) if ok else "not found within 120 s",
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", type=int, default=10)
    a = ap.parse_args()
    t.load_passwords()
    truth = load_truth()
    agents = pick_agents(truth, a.agents)
    ex = Executor()
    print(f"agents: {', '.join(agents)}")
    check_values(ex, truth, agents)
    check_own_rows(ex, truth, agents)
    check_bad_args(ex)
    check_denied()
    check_audit(ex)
    failed = [label for ok, label in t.results if not ok]
    print(f"\n{len(t.results) - len(failed)} of {len(t.results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
