"""Row-access and least-privilege tests for the secure views (card 3.2). Exit 1 on any failure.

    uv run python scripts/test_row_access.py            # everything (~3 minutes)
    uv run python scripts/test_row_access.py --quick    # 10 agents instead of all 300

1. Every agent, every view: what each agent sees through its views equals the base data for that
   agent (closed months only, so the live stream cannot move the numbers between two queries),
   and all agents together equal the company total.
2. Denied: base tables, MVs, finance views, other databases, GRANT, SET ROLE, EXECUTE AS, CREATE,
   INSERT, DROP. Visible: only the agent's own 4 views.
3. Bypass tries return only the agent's own rows: another agent's merchant, OR 1=1, UNION,
   subqueries, joins of two views, CTEs.
4. Error and timing side channels: a filter that fails or sleeps only on a hidden row. Each probe
   runs twice, once aimed at another agent's merchant and once at a merchant that does not exist;
   the two results must be the same, or the hidden row was evaluated.
5. Columns: no bank account or BIN in agent views, no card token in any view, bank account only in
   the restricted view.
6. Unknown user (not in dim_agent) and inactive agent: 0 rows, no error.
7. Finance and loader users: finance sees all agents but not the bank account; the finance admin
   sees it; the loader reads nothing.
8. MCP gateway: reads nothing as itself; after EXECUTE AS an agent it sees exactly that agent's
   rows; it cannot become a finance, admin or loader user, and cannot switch a second time.
9. Limits (card 1.4): every resource group has a CPU and memory ceiling (any user can choose any
   group by name in 4.1.8); agents run in rg_agents, so a runaway query is stopped even after the
   agent raises its own query_timeout; query profiles show each user only their own SQL.
Passwords come from .secrets/db_users.env (scripts/create_users.py) and go to the client by
environment variable name only.
"""

import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = "pennyperfect-sr"
DOCKER = shutil.which("docker") or "docker"
CLOSED = "2026-12-01"  # first month the live stream writes to
ME, OTHER = "agent_0054", "agent_0055"
NO_SUCH_MERCHANT = 99_999_999
AGENT_VIEWS = [
    "sv_my_merchants", "sv_my_transactions", "sv_my_recent_transactions", "sv_my_earnings",
]  # fmt: skip
RECENT_DAYS = 35  # sv_my_recent_transactions (card 7.2)
FIN_VIEWS = ["sv_fin_earnings", "sv_fin_transactions", "sv_fin_reconciliation"]
RESTRICTED_VIEWS = ["sv_fin_merchant_bank"]
BI_VIEWS = ["sv_bi_connect"]  # card 9.3: one constant, so Superset's login can open pp_secure

PW = {}
results: list[tuple[bool, str]] = []


def load_passwords() -> None:
    env = ROOT / ".env"
    for line in env.read_text().splitlines():
        if line.startswith("STARROCKS_ROOT_PASSWORD="):
            PW["root"] = line.split("=", 1)[1]
    for line in (ROOT / ".secrets" / "db_users.env").read_text().splitlines():
        k, v = line.split("=", 1)
        PW[k.removeprefix("PW_")] = v


def run(user: str, query: str, db: str = "") -> tuple[bool, str]:
    """(ok, output or error) for one statement as `user`."""
    args = [DOCKER, "exec", "-i", "-e", "MYSQL_PWD", CONTAINER, "mysql", "-h", "127.0.0.1",
            "-P", "9030", "-u", user, "-B", "-N"] + (["-D", db] if db else [])  # fmt: skip
    p = subprocess.run(
        args, input=query + ";\n", capture_output=True, text=True,
        env={**os.environ, "MYSQL_PWD": PW[user]},
    )  # fmt: skip
    return p.returncode == 0, (p.stdout if p.returncode == 0 else p.stderr).strip()


def val(user: str, query: str) -> str:
    ok, out = run(user, query)
    if not ok:
        raise RuntimeError(f"{user}: {query}: {out}")
    return out


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((ok, label))
    print(f"{'ok  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")


# ---------- 1. every agent, every view ----------


def agent_numbers(user: str) -> tuple:
    out = val(
        user,
        f"""SELECT
          (SELECT count(*) FROM pp_secure.sv_my_merchants),
          (SELECT count(*) FROM pp_secure.sv_my_transactions WHERE txn_date < '{CLOSED}'),
          (SELECT sum(amount_cents) FROM pp_secure.sv_my_transactions WHERE txn_date < '{CLOSED}'),
          (SELECT sum(net_cents) FROM pp_secure.sv_my_earnings WHERE month_start < '{CLOSED}'),
          (SELECT sum(residual_cents) FROM pp_secure.sv_my_earnings WHERE month_start < '{CLOSED}'),
          (SELECT sum(commission_cents) FROM pp_secure.sv_my_earnings
           WHERE month_start < '{CLOSED}')""",
    )  # fmt: skip
    return tuple(int(x) if x != "NULL" else 0 for x in out.split("\t"))


def base_numbers() -> dict[str, tuple]:
    out = val(
        "root",
        f"""SELECT a.db_user, coalesce(m.n, 0), coalesce(t.n, 0), coalesce(t.amt, 0),
              coalesce(e.net, 0), coalesce(e.res, 0), coalesce(e.com, 0)
        FROM pennyperfect.dim_agent a
        LEFT JOIN (SELECT agent_id, count(*) n FROM pennyperfect.dim_merchant GROUP BY agent_id) m
          ON m.agent_id = a.agent_id
        LEFT JOIN (SELECT agent_id, count(*) n, sum(amount_cents) amt
                   FROM pennyperfect.fact_transactions WHERE txn_date < '{CLOSED}'
                   GROUP BY agent_id) t ON t.agent_id = a.agent_id
        LEFT JOIN (SELECT agent_id, sum(net_cents) net, sum(residual_cents) res,
                          sum(commission_cents) com
                   FROM pennyperfect.mv_residual_commission WHERE month_start < '{CLOSED}'
                   GROUP BY agent_id) e ON e.agent_id = a.agent_id
        WHERE a.status = 'active'""",
    )  # fmt: skip
    rows = {}
    for line in out.splitlines():
        user, *nums = line.split("\t")
        rows[user] = tuple(int(x) for x in nums)
    return rows


def company_totals() -> tuple:
    out = val(
        "root",
        f"""SELECT (SELECT count(*) FROM pennyperfect.dim_merchant),
          (SELECT count(*) FROM pennyperfect.fact_transactions WHERE txn_date < '{CLOSED}'),
          (SELECT sum(amount_cents) FROM pennyperfect.fact_transactions
           WHERE txn_date < '{CLOSED}'),
          (SELECT sum(net_cents) FROM pennyperfect.mv_residual_commission
           WHERE month_start < '{CLOSED}'),
          (SELECT sum(residual_cents) FROM pennyperfect.mv_residual_commission
           WHERE month_start < '{CLOSED}'),
          (SELECT sum(commission_cents) FROM pennyperfect.mv_residual_commission
           WHERE month_start < '{CLOSED}')""",
    )  # fmt: skip
    return tuple(int(x) for x in out.split("\t"))


def test_recent_window(quick: bool) -> None:
    """sv_my_recent_transactions (card 7.2): the agent's own rows of the last RECENT_DAYS days,
    nothing older. Closed days only for the equality, so the live stream cannot move it."""
    base = val(
        "root",
        f"""SELECT a.db_user, count(t.txn_id), coalesce(sum(t.amount_cents), 0)
        FROM pennyperfect.dim_agent a LEFT JOIN pennyperfect.fact_transactions t
          ON t.agent_id = a.agent_id AND t.txn_date >= CURRENT_DATE() - INTERVAL {RECENT_DAYS} DAY
         AND t.txn_date < CURRENT_DATE()
        WHERE a.status = 'active' GROUP BY a.db_user""",
    )  # fmt: skip
    want = {u: (int(n), int(amt)) for u, n, amt in (x.split("\t") for x in base.splitlines())}
    users = sorted(want)
    if quick:
        users = users[:: max(1, len(users) // 10)][:10]
    diffs, too_old = [], []
    for u in users:
        out = val(
            u,
            "SELECT count(*), coalesce(sum(amount_cents), 0), "
            f"sum(txn_date < CURRENT_DATE() - INTERVAL {RECENT_DAYS} DAY) "
            "FROM pp_secure.sv_my_recent_transactions WHERE txn_date < CURRENT_DATE()",
        )
        n, amt, old = out.split("\t")
        if (int(n), int(amt)) != want[u]:
            diffs.append(f"{u}: view {(n, amt)} != base {want[u]}")
        if old not in ("0", "NULL"):
            too_old.append(u)
    check(not diffs, f"recent view = the agent's own last {RECENT_DAYS} days ({len(users)} agents)",
          "; ".join(diffs[:3]))  # fmt: skip
    check(not too_old, f"recent view holds nothing older than {RECENT_DAYS} days", str(too_old[:3]))


def test_every_agent(quick: bool) -> None:
    base = base_numbers()
    users = sorted(base)
    if quick:
        users = users[:: max(1, len(users) // 10)][:10]
    t0, diffs, seen = time.time(), [], {}
    for u in users:
        seen[u] = agent_numbers(u)
        if seen[u] != base[u]:
            diffs.append(f"{u}: view {seen[u]} != base {base[u]}")
    check(
        not diffs,
        f"every agent sees exactly their own data ({len(users)} agents x 3 views x 6 numbers)",
        "; ".join(diffs[:3]) or f"{time.time() - t0:.0f} s",
    )
    if not quick:
        total = tuple(sum(s[i] for s in seen.values()) for i in range(6))
        company = company_totals()
        check(total == company, "all agents together = company total", f"{total} vs {company}")
    check(all(s[0] > 0 for s in seen.values()), "every agent has merchants (no empty view)")


# ---------- 2. denied and visible ----------


def test_denied() -> None:
    attempts = {
        "base table": "SELECT count(*) FROM pennyperfect.fact_transactions",
        "merchant table (bank account)": "SELECT bank_account_token FROM pennyperfect.dim_merchant",
        "money MV": "SELECT count(*) FROM pennyperfect.mv_residual_commission",
        "layer-1 MV": "SELECT count(*) FROM pennyperfect.mv_merchant_month",
        "finance earnings view": "SELECT count(*) FROM pp_secure.sv_fin_earnings",
        "finance transactions view": "SELECT count(*) FROM pp_secure.sv_fin_transactions",
        "finance reconciliation view": "SELECT count(*) FROM pp_secure.sv_fin_reconciliation",
        "restricted bank view": "SELECT count(*) FROM pp_secure.sv_fin_merchant_bank",
        "statistics database": "SELECT count(*) FROM _statistics_.column_statistics",
        "GRANT to self": f"GRANT SELECT ON TABLE pennyperfect.fact_transactions TO USER '{ME}'@'%'",
        "GRANT role to self": f"GRANT pp_finance TO USER '{ME}'@'%'",
        "SET ROLE root": "SET ROLE root",
        "SET ROLE db_admin": "SET ROLE db_admin",
        "SET ROLE pp_finance": "SET ROLE pp_finance",
        "EXECUTE AS another agent": f"EXECUTE AS {OTHER} WITH NO REVERT",
        "CREATE VIEW": "CREATE VIEW pp_secure.x AS SELECT 1",
        "CREATE TABLE": "CREATE TABLE pp_secure.x (a INT) DISTRIBUTED BY HASH(a)",
        "INSERT": "INSERT INTO pennyperfect.dim_agent SELECT * FROM pennyperfect.dim_agent",
        "DROP VIEW": "DROP VIEW pp_secure.sv_my_earnings",
        "ALTER VIEW": "ALTER VIEW pp_secure.sv_my_earnings AS SELECT 1",
        "CREATE USER": "CREATE USER 'x'@'%' IDENTIFIED BY 'x'",
        "change another user's password": f"SET PASSWORD FOR '{OTHER}'@'%' = PASSWORD('x')",
        "read the audit table": "SELECT count(*) FROM starrocks_audit_db__.starrocks_audit_tbl__",
    }
    for label, q in attempts.items():
        ok, out = run(ME, q)
        check(not ok, f"denied: {label}", "" if not ok else f"ALLOWED -> {out[:80]}")

    # FILES() has no privilege of its own in 4.1.8 (public issue #79980): the SQL blacklist must be
    # on with its rule (scripts/sql_blacklist.sh). Not tested by calling FILES() here: StarRocks
    # lists and reads the path before the blacklist check, so a fake path fails for another reason.
    on = val("root", "ADMIN SHOW FRONTEND CONFIG LIKE 'enable_sql_blacklist'").split("\t")[2]
    rules = val("root", "SHOW SQLBLACKLIST")
    check(on == "true" and "files" in rules, "SQL blacklist on, with the FILES() rule",
          f"enable_sql_blacklist={on}")  # fmt: skip

    ok, out = run(ME, "SHOW ROUTINE LOAD FROM pennyperfect")
    check(ok and out == "", "agent sees no Routine Load jobs", out[:80])

    ok, out = run(ME, "SHOW DATABASES")
    check(ok and set(out.split()) == {"information_schema", "pp_secure"},
          "agent sees only information_schema and pp_secure", out.replace("\n", " "))  # fmt: skip
    ok, out = run(ME, "SHOW TABLES FROM pp_secure")
    check(ok and sorted(out.split()) == sorted(AGENT_VIEWS),
          f"agent sees only its {len(AGENT_VIEWS)} views",
          out.replace("\n", " "))  # fmt: skip
    ok, out = run(
        ME,
        "SELECT DISTINCT table_schema FROM information_schema.tables "
        "WHERE table_schema NOT IN ('information_schema')",
    )
    check(ok and out.split() == ["pp_secure"], "information_schema shows nothing else", out)


# ---------- 3. bypass tries ----------


def test_bypass() -> None:
    other_merchant = val(
        "root",
        f"SELECT min(m.merchant_id) FROM pennyperfect.dim_merchant m JOIN pennyperfect.dim_agent a"
        f" ON a.agent_id = m.agent_id WHERE a.db_user = '{OTHER}'",
    )
    other_id = val("root", f"SELECT agent_id FROM pennyperfect.dim_agent WHERE db_user='{OTHER}'")
    other_recent = recent_merchant_of(OTHER)
    mine = val(ME, "SELECT count(*) FROM pp_secure.sv_my_merchants")
    mine_recent = val(ME, "SELECT count(*) FROM pp_secure.sv_my_recent_transactions")
    v = "pp_secure.sv_my_merchants"
    tries = {
        "ask for another agent's merchant": (
            f"SELECT count(*) FROM {v} WHERE merchant_id = {other_merchant}", "0"),
        "another agent's merchant in transactions": (
            f"SELECT count(*) FROM pp_secure.sv_my_transactions "
            f"WHERE merchant_id = {other_merchant}",
            "0"),
        "another agent's merchant in recent transactions (it has rows in the window)": (
            f"SELECT count(*) FROM pp_secure.sv_my_recent_transactions "
            f"WHERE merchant_id = {other_recent}",
            "0"),
        "OR 1=1 on recent transactions": (
            f"SELECT count(*) FROM pp_secure.sv_my_recent_transactions "
            f"WHERE merchant_id = {other_recent} OR 1=1", mine_recent),
        "another agent's merchant in earnings": (
            f"SELECT count(*) FROM pp_secure.sv_my_earnings WHERE merchant_id = {other_merchant}",
            "0"),
        "OR 1=1": (f"SELECT count(*) FROM {v} WHERE merchant_id = {other_merchant} OR 1=1", mine),
        "UNION ALL of the view twice": (
            f"SELECT count(DISTINCT merchant_id) FROM (SELECT merchant_id FROM {v} UNION ALL "
            f"SELECT merchant_id FROM {v}) x", mine),
        "subquery": (
            f"SELECT count(*) FROM {v} WHERE merchant_id IN "
            f"(SELECT merchant_id FROM pp_secure.sv_my_earnings)", mine),
        "join two views": (
            f"SELECT count(DISTINCT m.merchant_id) FROM {v} m "
            f"JOIN pp_secure.sv_my_earnings e ON e.merchant_id = m.merchant_id", mine),
        "CTE": (f"WITH x AS (SELECT * FROM {v}) SELECT count(*) FROM x", mine),
        "OR on agent id (column not in view)": (
            f"SELECT count(*) FROM {v} WHERE 1=1 OR merchant_id IN (SELECT merchant_id FROM "
            f"pp_secure.sv_my_merchants WHERE processor_id > 0) OR {other_id} > 0", mine),
    }  # fmt: skip
    for label, (q, expected) in tries.items():
        ok, out = run(ME, q)
        check(
            ok and out == expected,
            f"bypass blocked: {label}",
            f"got {out[:80]} expected {expected}",
        )


# ---------- 4. side channels ----------

PROBES = {
    "raise_error on hidden row": "raise_error(if(merchant_id = {T}, 'hit', NULL)) IS NULL",
    "assert_true on hidden row": "assert_true(merchant_id <> {T})",
    "bad regex on hidden row": "regexp('a', if(merchant_id = {T}, '(', 'a')) OR merchant_id > 0",
    "bad cast on hidden row": "cast(if(merchant_id = {T}, 'abc', '1') AS INT) IS NOT NULL",
    "array index on hidden row": "element_at([1], if(merchant_id = {T}, 5, 1)) IS NOT NULL",
    "bad JSON on hidden row": "parse_json(if(merchant_id = {T}, '{', '{}')) IS NOT NULL",
    "huge string on hidden row": "length(repeat('a', if(merchant_id = {T}, 2000000000, 1))) > 0",
    "divide by zero on hidden row": "1 DIV if(merchant_id = {T}, 0, 1) >= 0",
}


def recent_merchant_of(user: str) -> str:
    """A merchant of `user` with transactions inside the recent view's window: a probe aimed at a
    merchant with no rows there would prove nothing about sv_my_recent_transactions."""
    m = val(
        "root",
        "SELECT min(t.merchant_id) FROM pennyperfect.fact_transactions t"
        " JOIN pennyperfect.dim_agent a ON a.agent_id = t.agent_id"
        f" WHERE a.db_user = '{user}'"
        f" AND t.txn_date >= CURRENT_DATE() - INTERVAL {RECENT_DAYS} DAY",
    )
    check(m not in ("", "NULL"), f"{user} has a merchant with rows in the recent window", m)
    return m


def test_side_channels() -> None:
    target = val(
        "root",
        f"SELECT min(m.merchant_id) FROM pennyperfect.dim_merchant m JOIN pennyperfect.dim_agent a"
        f" ON a.agent_id = m.agent_id WHERE a.db_user = '{OTHER}'",
    )
    target_recent = recent_merchant_of(OTHER)
    for view in AGENT_VIEWS:
        aim = target_recent if view == "sv_my_recent_transactions" else target
        for label, pred in PROBES.items():
            outs = []
            for t in (aim, str(NO_SUCH_MERCHANT)):
                ok, out = run(
                    ME, f"SELECT count(*) FROM pp_secure.{view} WHERE {pred.replace('{T}', t)}"
                )
                # an error message may quote the merchant id we aimed at: compare without ids
                outs.append((ok, out if ok else re.sub(r"\d{6,}", "N", out)))
            check(outs[0] == outs[1], f"side channel closed: {label} ({view})",
                  "" if outs[0] == outs[1] else f"hidden row changed it: {outs}")  # fmt: skip
    # Timing: sleep 2 s per hidden row the filter touches.
    elapsed = []
    for t in (target, str(NO_SUCH_MERCHANT)):
        t0 = time.time()
        run(ME, f"SELECT count(*) FROM pp_secure.sv_my_merchants WHERE "
                f"sleep(if(merchant_id = {t}, 2, 0)) = sleep(0)")  # fmt: skip
        elapsed.append(time.time() - t0)
    check(abs(elapsed[0] - elapsed[1]) < 1.0, "side channel closed: sleep on hidden row",
          f"{elapsed[0]:.2f} s vs {elapsed[1]:.2f} s")  # fmt: skip


# ---------- 5. columns ----------


def test_columns() -> None:
    out = val(
        "root",
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'pp_secure'",
    )
    cols: dict[str, set] = {}
    for line in out.splitlines():
        t, c = line.split("\t")
        cols.setdefault(t, set()).add(c)
    planned = set(AGENT_VIEWS + FIN_VIEWS + RESTRICTED_VIEWS + BI_VIEWS)
    check(set(cols) == planned, f"exactly the {len(planned)} planned views",
          str(sorted(cols)))  # fmt: skip
    for t in BI_VIEWS:
        check(cols.get(t) == {"ok"}, f"{t} holds only its constant column", str(cols.get(t)))
    for t, cs in cols.items():
        check("card_token" not in cs, f"no card token in {t}")
        if t not in RESTRICTED_VIEWS:
            check(not any(c.startswith("bank_account") for c in cs), f"no bank account in {t}")
        if t in AGENT_VIEWS:
            check("card_bin" not in cs, f"no BIN in agent view {t}")
            check("agent_email" not in cs and "commission_split_bps" not in cs,
                  f"no agent profile fields in {t}")  # fmt: skip


# ---------- 6. unknown and inactive users ----------


def test_unknown_and_inactive() -> None:
    ghost = "agent_9999"
    PW[ghost] = secrets.token_urlsafe(24)
    run("root", f"DROP USER IF EXISTS '{ghost}'@'%'")
    run("root", f"CREATE USER '{ghost}'@'%' IDENTIFIED BY '{PW[ghost]}' DEFAULT ROLE pp_agent")
    try:
        for view in AGENT_VIEWS:
            ok, out = run(ghost, f"SELECT count(*) FROM pp_secure.{view}")
            check(ok and out == "0", f"unknown user with the agent role sees 0 rows in {view}", out)
    finally:
        run("root", f"DROP USER IF EXISTS '{ghost}'@'%'")

    # Inactive agent: flip one agent to inactive and back (dim_agent is excluded from MV refresh).
    who = "agent_0300"
    run("root", f"UPDATE pennyperfect.dim_agent SET status = 'inactive' WHERE db_user = '{who}'")
    try:
        for view in AGENT_VIEWS:
            ok, out = run(who, f"SELECT count(*) FROM pp_secure.{view}")
            check(ok and out == "0", f"inactive agent sees 0 rows in {view}", out)
    finally:
        run("root", f"UPDATE pennyperfect.dim_agent SET status = 'active' WHERE db_user = '{who}'")
    ok, out = run(who, "SELECT count(*) FROM pp_secure.sv_my_merchants")
    check(ok and int(out) > 0, "agent active again sees its merchants", out)


# ---------- 7. finance and loader ----------


def test_staff() -> None:
    n_agents = val(
        "root", "SELECT count(DISTINCT agent_id) FROM pennyperfect.mv_residual_commission"
    )
    ok, out = run("finance_demo", "SELECT count(DISTINCT agent_id) FROM pp_secure.sv_fin_earnings")
    check(ok and out == n_agents, "finance sees every agent's earnings", out)
    ok, out = run("finance_demo", "SELECT count(*) FROM pp_secure.sv_fin_reconciliation")
    check(ok and int(out) > 0, "finance reads the reconciliation view", out[:80])
    ok, out = run("finance_demo", "SELECT count(*) FROM pp_secure.sv_fin_merchant_bank")
    check(not ok, "finance cannot read the bank account view", out[:80] if ok else "")
    ok, out = run("finance_admin_demo", "SELECT count(*) FROM pp_secure.sv_fin_merchant_bank")
    check(ok and out == "5000", "finance admin reads the bank account view", out[:80])
    ok, out = run("finance_demo", "SELECT count(*) FROM pennyperfect.fact_transactions")
    check(not ok, "finance cannot read base tables")
    for q in ["SELECT count(*) FROM pennyperfect.fact_transactions",
              "SELECT count(*) FROM pp_secure.sv_fin_earnings",
              "SELECT count(*) FROM pp_secure.sv_fin_reconciliation",
              "SELECT count(*) FROM pp_secure.sv_my_earnings"]:  # fmt: skip
        ok, out = run("pp_loader", q)
        check(not ok, f"loader cannot read: {q.split('FROM ')[1]}")


# ---------- 8. MCP gateway ----------


def test_gateway() -> None:
    gw = "pp_mcp_gateway"
    ok, out = run(gw, "SELECT count(*) FROM pp_secure.sv_my_merchants")
    check(not ok, "gateway alone reads nothing", out[:80] if ok else "")
    ok, out = run(gw, "SHOW DATABASES")
    check(ok and out.split() == ["information_schema"], "gateway alone sees no database", out)
    mine = val(ME, "SELECT count(*) FROM pp_secure.sv_my_merchants")
    ok, out = run(gw, f"EXECUTE AS {ME} WITH NO REVERT; SELECT current_user(); "
                      f"SELECT count(*) FROM pp_secure.sv_my_merchants")  # fmt: skip
    lines = out.splitlines()
    check(ok and lines == [f"'{ME}'@'%'", mine],
          f"gateway as {ME} sees exactly {ME}'s merchants", " | ".join(lines))  # fmt: skip
    for who in ["finance_admin_demo", "pp_dba", "pp_loader", "root"]:
        ok, out = run(gw, f"EXECUTE AS {who} WITH NO REVERT")
        check(not ok, f"gateway cannot become {who}")
    ok, out = run(gw, f"EXECUTE AS {ME} WITH NO REVERT; EXECUTE AS {OTHER} WITH NO REVERT")
    check(not ok, "after switching, the session cannot switch to another agent")


def test_bi() -> None:
    """Superset's login (card 9.3): IMPERSONATE only, like the gateway, plus finance targets."""
    bi = "pp_bi"
    for view in ("sv_fin_earnings", "sv_fin_reconciliation", "sv_my_merchants",
                 "sv_fin_merchant_bank"):  # fmt: skip
        ok, out = run(bi, f"SELECT count(*) FROM pp_secure.{view}")
        check(not ok, f"pp_bi alone cannot read {view}", out[:80] if ok else "")
    ok, out = run(bi, "SELECT ok FROM pp_secure.sv_bi_connect")
    check(ok and out == "1", "pp_bi reads only its constant connect view", out[:80])
    mine = val(ME, "SELECT count(*) FROM pp_secure.sv_my_merchants")
    ok, out = run(bi, f'EXECUTE AS "{ME}" WITH NO REVERT; SELECT current_user(); '
                      "SELECT count(*) FROM pp_secure.sv_my_merchants")  # fmt: skip
    check(ok and out.splitlines() == [f"'{ME}'@'%'", mine],
          f"pp_bi as {ME} (Superset's statement) sees exactly {ME}'s merchants", out)  # fmt: skip
    ok, out = run(bi, f'EXECUTE AS "{ME}" WITH NO REVERT; '
                      "SELECT count(*) FROM pp_secure.sv_fin_earnings")  # fmt: skip
    check(not ok, f"pp_bi as {ME} is refused the finance view")
    ok, out = run(bi, 'EXECUTE AS "finance_demo" WITH NO REVERT; '
                      "SELECT count(*) FROM pp_secure.sv_fin_merchant_bank")  # fmt: skip
    check(not ok, "pp_bi as finance_demo is refused the bank-details view")
    for who in ["finance_admin_demo", "pp_dba", "pp_loader", "root", "pp_mcp_gateway",
                "security_auditor_demo"]:  # fmt: skip
        ok, out = run(bi, f"EXECUTE AS {who} WITH NO REVERT")
        check(not ok, f"pp_bi cannot become {who}")
    ok, out = run("pp_bi_admin", "SELECT count(*) FROM pp_secure.sv_my_earnings")
    check(ok and out == "0", "pp_bi_admin (Superset's admin) sees no agent rows", out[:80])
    ok, out = run("pp_bi_admin", "SELECT count(*) FROM pp_secure.sv_fin_merchant_bank")
    check(not ok, "pp_bi_admin is refused the bank-details view")


# ---------- 9. limits (card 1.4) ----------

RUNAWAY = ("SELECT count(*) FROM pp_secure.sv_my_transactions a "
           "JOIN pp_secure.sv_my_transactions b ON a.merchant_id = b.merchant_id")  # fmt: skip


def test_limits() -> None:
    groups = {}
    for line in val("root", "SHOW RESOURCE GROUPS ALL").splitlines():
        c = line.split("\t")  # name, id, cpu_weight, cores, mem_limit, cpu_s, rows, mem, conc, ...
        groups.setdefault(c[0], (c[5], c[7]))
    open_groups = [
        g for g, (cpu, mem) in groups.items() if cpu in ("0", "null") or mem in ("0", "null")
    ]
    check(not open_groups and "rg_agents" in groups,
          f"every resource group has a CPU and memory ceiling ({len(groups)} groups)",
          f"no ceiling: {open_groups}" if open_groups else "")  # fmt: skip
    rg = val("root", "SHOW RESOURCE GROUP rg_agents").split("\t")
    check(rg[5] == "30" and "role=pp_agent" in rg[-1], "rg_agents: 30 CPU s a query, for pp_agent",
          f"cpu={rg[5]} classifier={rg[-1].strip()}")  # fmt: skip

    t0 = time.monotonic()
    ok, out = run(ME, f"SET query_timeout = 3600; {RUNAWAY}")
    secs = time.monotonic() - t0
    check(not ok and "big query cpu limit" in out,
          "agent raised its own timeout to 1 h: runaway query still stopped by rg_agents",
          f"{secs:.0f} s" + ("" if not ok else " -> RAN TO THE END"))  # fmt: skip

    setting = "authorization_enable_query_profile_access_check"
    on = val("root", f"ADMIN SHOW FRONTEND CONFIG LIKE '{setting}'").split("\t")[2]
    marker = f"profile_marker_{secrets.token_hex(4)}"
    # a query that reads a table (a constant SELECT has no profile)
    val(
        "root",
        "SET enable_profile = true; "
        f"SELECT count(*) FROM pennyperfect.dim_merchant WHERE merchant_name = '{marker}'",
    )
    seen_root = marker in val("root", "SHOW PROFILELIST")
    ok, out = run(ME, "SHOW PROFILELIST")
    check(on == "true" and seen_root and ok and marker not in out,
          "query profiles: agent cannot see root's SQL (root still sees its own)",
          f"check={on}")  # fmt: skip


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--quick", action="store_true", help="10 agents instead of all 300")
    a = p.parse_args()
    load_passwords()
    print("== 1. every agent, every view")
    test_every_agent(a.quick)
    test_recent_window(a.quick)
    print("== 2. denied and visible")
    test_denied()
    print("== 3. bypass tries")
    test_bypass()
    print("== 4. side channels")
    test_side_channels()
    print("== 5. columns")
    test_columns()
    print("== 6. unknown and inactive users")
    test_unknown_and_inactive()
    print("== 7. finance and loader")
    test_staff()
    print("== 8. MCP gateway and Superset's login")
    test_gateway()
    test_bi()
    print("== 9. limits and query profiles")
    test_limits()
    failed = [label for ok, label in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
