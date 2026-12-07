#!/usr/bin/env python3
"""Live check of the Superset dashboards (card 9.3). No API cost (no AI).

    make bi-check      (after make bi-up and make bi-setup)

Through Superset's own API, as the people who use it, and in StarRocks:
 1. Finance totals equal the reports to the cent: the 12-month residual (residual_12m_finance.sql),
    the statement exceptions (statement_reconciliation.sql) and last month's commission, each run
    as finance_demo.
 2. Sofia and Zoe get their own numbers from the same chart, equal to the card 7.2 tile SQL run as
    each of them, and different from each other.
 3. With the cache on, Zoe right after Sofia still gets Zoe's numbers.
 4. An agent can't open the finance dashboard or its charts; CSV export and SQL Lab are refused.
 5. In StarRocks: pp_bi alone reads nothing, and as an agent it is refused the finance view.
 6. StarRocks' audit shows every dashboard query as user pp_bi, run as the person
    (authorizedUser), and which resource group the agents' queries used.
 7. Every chart answers in < 1 s without cache; security headers on; telemetry off.
Exit 0 only if all hold.
"""

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.superset_api import BASE, APIError, Superset  # noqa: E402

SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
DOCKER = "docker"
PEOPLE = ("finance_demo", "agent_0054", "agent_0121")
fails: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        fails.append(what)


def sr(sql: str, user: str | None = None) -> tuple[int, list[list[str]]]:
    env = dict(os.environ)
    env.pop("SR_USER", None)
    if user:
        env["SR_USER"] = user
    p = subprocess.run(  # noqa: S603 (our script; fixed SQL)
        [SR_SQL, "-B", "-N"], input=sql, capture_output=True, text=True, env=env
    )
    return p.returncode, [x.split("\t") for x in p.stdout.splitlines() if x]


def sql_file(rel: str) -> str:
    return (ROOT / rel).read_text()


def cents(value) -> int:
    """Superset sends numbers as JSON floats: back to exact cents through Decimal."""
    return int((Decimal(str(value)) * 100).quantize(Decimal(1)))


def month(value) -> str:
    return datetime.fromtimestamp(value / 1000, UTC).strftime("%Y-%m")


def charts_by_name(api: Superset) -> dict[str, int]:
    rows = api.call("GET", "/api/v1/chart/?q=(page_size:100)")["result"]
    return {c["slice_name"]: c["id"] for c in rows}


def data(api: Superset, chart_id: int, force: bool = False) -> tuple[dict, float]:
    t0 = time.perf_counter()
    out = api.call("GET", f"/api/v1/chart/{chart_id}/data/" + ("?force=true" if force else ""))
    return out["result"][0], time.perf_counter() - t0


def finance(api: Superset) -> list[int]:
    ids = charts_by_name(api)
    # 1a. 12-month residual by month and processor
    res, _ = data(api, ids["Residual by month and processor (last 12 closed months)"])
    got = {
        (month(r["month_start"]), r["processor_name"]): cents(r["Residual ($)"])
        for r in res["data"]
    }
    report = sql_file("sql/reports/residual_12m_finance.sql")
    # The report names its months (Dec 2025 to Nov 2026); the dashboard shows the last 12 closed
    # months. Run the same report SQL over the dashboard's window, asked from StarRocks' clock.
    _, win = sr(
        "SELECT date_trunc('month', CURRENT_DATE()) - INTERVAL 12 MONTH, "
        "date_trunc('month', CURRENT_DATE());",
        "finance_demo",
    )
    start, end = (w[:10] for w in win[0])
    if "'2025-12-01'" not in report or "'2026-12-01'" not in report:
        raise SystemExit("residual_12m_finance.sql changed its window: update bi_check.py")
    report = report.replace("'2025-12-01'", f"'{start}'").replace("'2026-12-01'", f"'{end}'")
    rc, rows = sr(report, "finance_demo")
    want = {(r[0], r[1]): int(r[5]) for r in rows}
    check(
        rc == 0 and got == want and len(want) == 36,
        f"12-month residual {start[:7]} to {end[:7]} (end excluded): {len(got)} month x "
        "processor cells equal the report to the cent "
        f"(total ${Decimal(sum(want.values())) / 100:,.2f})",
    )
    # 1b. statement exceptions
    res, _ = data(api, ids["Statement exceptions: what processors owe us"])
    got = {
        (month(r["month_start"]), r["processor_name"]): (
            cents(r["Owed to us ($)"]),
            cents(r["Over-paid ($)"]),
            cents(r["Unknown ($)"]),
        )
        for r in res["data"]
    }
    rc, rows = sr(sql_file("sql/reports/statement_reconciliation.sql"), "finance_demo")
    want = {(r[0][:7], r[1]): (int(r[7]), int(r[8]), int(r[9])) for r in rows}
    check(
        rc == 0 and got == want and want,
        f"statement exceptions: {len(got)} rows equal statement_reconciliation.sql",
    )
    # 1c. last closed month's commission
    res, _ = data(api, ids["Commission owed to agents, last closed month"])
    rc, rows = sr(
        "SELECT SUM(commission_cents) FROM pp_secure.sv_fin_earnings WHERE month_start = "
        "date_trunc('month', CURRENT_DATE()) - INTERVAL 1 MONTH;",
        "finance_demo",
    )
    got_c = cents(res["data"][0]["Commission ($)"])
    check(
        rc == 0 and got_c == int(rows[0][0]),
        f"last closed month's commission ${Decimal(got_c) / 100:,.2f} equals the view",
    )
    # 1d. commission by agent: one row per agent id (names repeat), equal to the view
    res, _ = data(api, ids["Commission owed by agent, last closed month"])
    got = {int(r["agent_id"]): cents(r["Commission ($)"]) for r in res["data"]}
    rc, rows = sr(
        "SELECT agent_id, SUM(commission_cents) c FROM pp_secure.sv_fin_earnings WHERE "
        "month_start = date_trunc('month', CURRENT_DATE()) - INTERVAL 1 MONTH "
        "GROUP BY agent_id;",
        "finance_demo",
    )
    want = {int(r[0]): int(r[1]) for r in rows}
    rc2, named = sr(
        "SELECT count(DISTINCT agent_id) FROM pp_secure.sv_fin_earnings WHERE "
        "agent_name = 'Sofia Okafor';",
        "finance_demo",
    )
    check(
        rc == 0 and rc2 == 0 and got == want and 54 in got and int(named[0][0]) > 1,
        f"commission by agent: all {len(got)} agents, per agent id, equal the view (agent 54 Sofia "
        f"${Decimal(got.get(54, 0)) / 100:,.2f}; {named[0][0] if named else '?'} agents share "
        "her name and are not added together)",
    )
    return list(ids.values())


def agents() -> tuple[dict, int]:
    seen, apis = {}, {}
    for user in ("agent_0054", "agent_0121"):
        api = apis[user] = Superset(user)
        ids = charts_by_name(api)
        res, _ = data(api, ids["My commission, this month and last"], force=True)
        got = {month(r["month_start"]): cents(r["Commission ($)"]) for r in res["data"]}
        rc, rows = sr(sql_file("sql/dashboards/agent_home/03_month_to_date_commission.sql"), user)
        want = {r[0][:7]: int(r[1]) for r in rows}
        shown = ", ".join(f"{m} ${Decimal(c) / 100:,.2f}" for m, c in sorted(got.items()))
        check(
            rc == 0 and got == want and want,
            f"{user}: own commission tile equals the 7.2 SQL run as {user} ({shown})",
        )
        seen[user] = got
    check(seen["agent_0054"] != seen["agent_0121"], "Sofia and Zoe get different numbers")
    # 3. cache: Sofia twice (the second from cache), then Zoe
    sofia, zoe = apis["agent_0054"], apis["agent_0121"]
    cid = charts_by_name(sofia)["My commission, this month and last"]
    data(sofia, cid, force=True)
    s2, _ = data(sofia, cid)
    z, _ = data(zoe, cid)
    check(s2.get("is_cached") is True, "cache on: Sofia's second load came from the cache")
    check(
        bool(s2["data"]) and bool(z["data"]) and z["data"] != s2["data"]
        and z.get("cache_key") and z.get("cache_key") != s2.get("cache_key"),
        f"no shared cache: Zoe and Sofia have different cache keys and different numbers "
        f"(Sofia {len(s2['data'])} rows, Zoe {len(z['data'])} rows)",
    )  # fmt: skip
    # 4. agent vs finance objects; CSV; SQL Lab
    status, _ = zoe.raw("GET", "/api/v1/dashboard/month-end-close")
    check(status in (403, 404), f"agent opens the finance dashboard: refused ({status})")
    return apis, cid


def refusals(fin: Superset, fin_chart_ids: list[int], apis: dict, agent_chart: int) -> None:
    zoe = apis["agent_0121"]
    db_id = Superset("pp_bi_admin").find("database", "database_name", "PennyPerfect StarRocks")[0][
        "id"
    ]
    status, _ = zoe.raw("GET", f"/api/v1/chart/{fin_chart_ids[0]}/data/")
    check(status in (403, 404), f"agent reads a finance chart's data: refused ({status})")
    for who, api, cid in (("finance", fin, fin_chart_ids[0]), ("agent", zoe, agent_chart)):
        status, _ = api.raw("GET", f"/api/v1/chart/{cid}/data/?format=csv")
        check(status == 403, f"{who}: CSV export refused ({status})")
        status, _ = api.raw(
            "POST",
            "/api/v1/sqllab/execute/",
            {"database_id": db_id, "sql": "SELECT 1", "runAsync": False},
        )
        check(status in (401, 403), f"{who}: SQL Lab refused ({status}, database {db_id})")
    # 5. StarRocks itself
    rc, _ = sr("SELECT count(*) FROM pp_secure.sv_fin_earnings;", "pp_bi")
    check(rc != 0, "StarRocks: pp_bi alone is refused the finance view")
    rc, _ = sr(
        'EXECUTE AS "agent_0121" WITH NO REVERT;\nSELECT count(*) FROM pp_secure.sv_fin_earnings;',
        "pp_bi",
    )
    check(rc != 0, "StarRocks: pp_bi acting as an agent is refused the finance view")


def speed(fin: Superset, apis: dict) -> None:
    worst, at_limit = [], []
    for api in (fin, apis["agent_0054"]):
        for name, cid in charts_by_name(api).items():
            res, sec = data(api, cid, force=True)
            worst.append((sec, f"{api.username}: {name}"))
            limit = json.loads(api.call("GET", f"/api/v1/chart/{cid}")["result"]["params"]).get(
                "row_limit"
            )
            if limit and res["rowcount"] >= int(limit):
                at_limit.append(f"{name} ({res['rowcount']} of {limit})")
    # Superset shows "row limit reached, the chart may show partial data" when this happens
    check(not at_limit, f"no chart reached its row limit (no partial data) {at_limit or ''}")
    worst.sort(reverse=True)
    check(
        worst[0][0] < 1.0,
        f"{len(worst)} chart loads without cache, slowest {worst[0][0]:.2f} s "
        f"({worst[0][1]}); median {worst[len(worst) // 2][0]:.2f} s",
    )


def audit(since: str) -> None:
    q = (
        "SELECT authorizedUser, resourceGroup, count(*) FROM starrocks_audit_db__."
        "starrocks_audit_tbl__ WHERE `user` = 'pp_bi' AND isQuery = 1 AND state <> 'ERR' AND "
        f"`timestamp` >= '{since}' AND stmt NOT LIKE '%sv_bi_connect%' "
        "GROUP BY 1, 2 ORDER BY 1, 2;"
    )
    rows: list[list[str]] = []
    print("Waiting for the StarRocks audit log (up to 2.5 minutes)...")
    for _ in range(30):
        rows = sr(q, "security_auditor_demo")[1]
        if {f"'{p}'@'%'" for p in PEOPLE} <= {r[0] for r in rows}:
            break
        time.sleep(5)
    for r in rows:
        print(
            f"     audit: user pp_bi, ran as {r[0]}, resource group {r[1] or '-'}: {r[2]} queries"
        )
    people = {r[0] for r in rows}
    check(
        {f"'{p}'@'%'" for p in PEOPLE} <= people,
        "audit: dashboard queries ran as finance_demo, agent_0054 and agent_0121",
    )
    agent_groups = {r[1] for r in rows if r[0].startswith("'agent_")}
    check(
        agent_groups == {"rg_agents"},
        f"audit: agents' dashboard queries ran in resource group {sorted(agent_groups)}",
    )
    # As itself pp_bi only sets up connections (SET NAMES, server variables, SHOW CATALOGS):
    # it must never read a view. Refused attempts (state ERR, this script's own tests) don't count.
    own = sr(
        "SELECT count(*) FROM starrocks_audit_db__.starrocks_audit_tbl__ WHERE `user` = "
        "'pp_bi' AND authorizedUser = \"'pp_bi'@'%'\" AND state <> 'ERR' AND "
        f"`timestamp` >= '{since}' AND stmt LIKE '%sv\\_%' AND stmt NOT LIKE "
        "'%sv_bi_connect%';",
        "security_auditor_demo",
    )[1]
    check(
        own == [["0"]], f"audit: pp_bi as itself read no view ({own[0][0] if own else '?'} reads)"
    )


def setup_checks() -> None:
    req = __import__("urllib.request").request.Request(BASE + "/login/")
    with __import__("urllib.request").request.urlopen(req) as r:  # noqa: S310 (localhost)
        csp = r.headers.get("Content-Security-Policy", "")
    check("default-src" in csp, "Talisman: Content-Security-Policy header on the login page")
    out = subprocess.run(
        [DOCKER, "exec", "pennyperfect-superset", "printenv", "SCARF_ANALYTICS"],  # noqa: S603,S607
        capture_output=True,
        text=True,
    ).stdout.strip()
    check(out == "False", "telemetry off (SCARF_ANALYTICS=False)")


def main() -> int:
    since = sr("SELECT DATE_FORMAT(NOW() - INTERVAL 5 SECOND, '%Y-%m-%d %H:%i:%s');")[1][0][0]
    try:
        setup_checks()
        fin = Superset("finance_demo")
        fin_ids = finance(fin)
        apis, agent_chart = agents()
        refusals(fin, fin_ids, apis, agent_chart)
        speed(fin, apis)
    except APIError as e:
        check(False, f"Superset API: {e}")
    audit(since)
    print(
        ("OK: " if not fails else f"FAIL: {len(fails)} of the checks: ")
        + "Superset dashboards run as the person, numbers to the cent, refusals hold"
    )
    return 1 if fails else 0


if __name__ == "__main__":
    json.dumps({})
    sys.exit(main())
