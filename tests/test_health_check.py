"""Weekly health check (card 7.1): every check's rules, without a cluster."""

import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from health import checks as c
from health.__main__ import CONTROLS, PARAMS, canary_hits, parse_metrics, render

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 7, 5, 0, 0)


def job(name, state="RUNNING", errors=0, lag=1, created=NOW - timedelta(days=1), why=""):
    return {
        "NAME": name,
        "STATE": state,
        "CREATE_TIME": created,
        "REASONS_OF_STATE_CHANGED": why,
        "STATISTICS": f'{{"errorRows": {errors}}}',
        "OFFSET_LAG": f'{{"0": "{lag}"}}',
    }


def healthy_jobs():
    return [job(n) for n in c.EXPECTED_JOBS]


# ---------- health


def test_routine_load_ok_and_old_stopped_generations_ignored():
    rows = healthy_jobs() + [
        job("pp_transactions_stream", "STOPPED", created=NOW - timedelta(days=9))
    ]
    assert c.routine_load(rows).status == "ok"


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"state": "PAUSED", "why": "too many errors"}, "fail"),
        ({"state": "NEED_SCHEDULE"}, "warn"),
        ({"errors": 3}, "warn"),
        ({"lag": 300_001}, "fail"),
    ],
)
def test_routine_load_problems(change, status):
    rows = healthy_jobs()[1:] + [job(c.EXPECTED_JOBS[0], **change)]
    assert c.routine_load(rows).status == status


def test_routine_load_missing_job_fails():
    r = c.routine_load(healthy_jobs()[1:])
    assert r.status == "fail" and any("missing" in line for line in r.lines)


def mv(
    state="SKIPPED", active="true", minutes_ago=5, schedule="PERIODICAL START(x) EVERY(15 MINUTES)"
):
    return {
        "TABLE_SCHEMA": "pennyperfect",
        "TABLE_NAME": "mv_a",
        "IS_ACTIVE": active,
        "INACTIVE_REASON": "base table dropped" if active != "true" else "",
        "LAST_REFRESH_STATE": state,
        "LAST_REFRESH_FINISHED_TIME": NOW - timedelta(minutes=minutes_ago),
        "LAST_REFRESH_ERROR_MESSAGE": "boom" if state == "FAILED" else "",
        "SCHEDULE": schedule,
    }


@pytest.mark.parametrize(
    ("m", "failed", "status"),
    [
        (mv(), [], "ok"),  # SKIPPED = it ran and found nothing new
        (mv(active="false"), [], "fail"),
        (mv(state="FAILED"), [], "fail"),
        (mv(minutes_ago=46), [], "fail"),  # 3 x 15 minutes without a run
        (
            mv(minutes_ago=600, schedule="EVENT_TRIGGERED"),
            [],
            "ok",
        ),  # runs only when the base changes
        (mv(), [{"TASK_NAME": "mv-1", "n": 2, "last_failed": NOW}], "warn"),
    ],
)
def test_mv_refresh(m, failed, status):
    other = mv() | {"TABLE_NAME": "mv_residual_commission"}
    assert (
        c.mv_refresh([m | {"TABLE_NAME": "mv_merchant_month"}, other], failed, NOW).status == status
    )


def test_mv_refresh_fails_when_an_expected_mv_is_not_visible():
    """A lost REFRESH grant or a dropped MV must not shrink the check to "1 MV, ok"."""
    r = c.mv_refresh([mv() | {"TABLE_NAME": "mv_merchant_month"}], [], NOW)
    assert r.status == "fail" and any("mv_residual_commission" in x for x in r.lines)


def test_schedule_seconds():
    assert c.schedule_seconds("PERIODICAL START(2026-12-05T05:44:30) EVERY(15 MINUTES)") == 900
    assert c.schedule_seconds("EVENT_TRIGGERED") is None


def metrics(score=20, rowsets=9, avail=0.8, alive=1):
    text = f"""# TYPE x gauge
starrocks_fe_max_tablet_compaction_score{{is_leader="true"}} {score}
starrocks_be_max_tablet_rowset_num {rowsets}
node_info{{type="fe_node_num", state="total"}} 1
node_info{{type="fe_node_num", state="alive"}} 1
node_info{{type="be_node_num", state="total"}} 1
node_info{{type="be_node_num", state="alive"}} {alive}
starrocks_be_disks_total_capacity{{path="/data"}} 1000
starrocks_be_disks_avail_capacity{{path="/data"}} {avail * 1000}
"""
    m = parse_metrics(text)
    return m, m


@pytest.mark.parametrize(
    ("kw", "status"),
    [
        ({}, "ok"),
        ({"score": 101}, "warn"),
        ({"score": 801}, "fail"),
        ({"rowsets": 701}, "warn"),
        ({"rowsets": 1000}, "fail"),
    ],
)
def test_compaction_thresholds_from_the_docs(kw, status):
    assert c.compaction(*metrics(**kw)).status == status


@pytest.mark.parametrize(
    ("kw", "status"),
    [
        ({}, "ok"),
        ({"avail": 0.15}, "warn"),
        ({"avail": 0.05}, "fail"),
        ({"alive": 0}, "fail"),
    ],
)
def test_nodes_and_disk(kw, status):
    assert c.nodes_and_disk(*metrics(**kw)).status == status


def test_a_silent_metrics_endpoint_fails_not_ok():
    assert c.nodes_and_disk({}, {}).status == "fail"
    assert c.compaction({}, {}).status == "unknown"


def test_parse_metrics_reads_labels_and_skips_comments():
    m = parse_metrics('# HELP a b\nnode_info{type="be_node_num", state="alive"} 3\nup 1\n')
    assert m["node_info"] == [({"type": "be_node_num", "state": "alive"}, 3.0)]
    assert m["up"] == [({}, 1.0)]


@pytest.mark.parametrize(
    ("total", "errors", "status"),
    [(100, 5, "ok"), (100, 6, "warn"), (100, 11, "fail"), (0, 0, "ok")],
)
def test_query_errors(total, errors, status):
    assert c.query_errors({"total": total, "errors": errors}).status == status


def test_slow_queries():
    rows = [{"shape": "select n from v where a = ?", "n": 40, "p95_ms": 6000, "max_ms": 9000}]
    assert c.slow_queries(rows).status == "warn"
    assert c.slow_queries([]).status == "ok"


# ---------- quiet failures


def test_audit_fresh():
    assert c.audit_fresh(NOW - timedelta(seconds=30), NOW).status == "ok"
    assert c.audit_fresh(NOW - timedelta(minutes=6), NOW).status == "fail"
    assert c.audit_fresh(None, NOW).status == "fail"


def test_ai_log_fresh():
    """The two AI logs move together; one falling behind means its loader stopped."""
    assert c.ai_log_fresh(NOW, NOW - timedelta(seconds=60), NOW).status == "ok"
    late = c.ai_log_fresh(NOW, NOW - timedelta(minutes=10), NOW)
    assert late.status == "fail" and "answers log behind" in late.value
    assert "tool calls log behind" in c.ai_log_fresh(NOW - timedelta(minutes=10), NOW, NOW).value
    assert c.ai_log_fresh(NOW, None, NOW).status == "fail"
    assert c.ai_log_fresh(None, None, NOW).status == "ok"  # no AI traffic is not a failure


def test_ai_outcomes_catch_an_empty_api_credit():
    """Dec 7: the credit ran out and nothing said so. Every answer would be error or fallback."""
    assert c.ai_outcomes([{"outcome": "answered", "n": 100}]).status == "ok"
    assert (
        c.ai_outcomes([{"outcome": "answered", "n": 90}, {"outcome": "fallback", "n": 10}]).status
        == "warn"
    )
    assert (
        c.ai_outcomes([{"outcome": "error", "n": 30}, {"outcome": "answered", "n": 70}]).status
        == "fail"
    )


# ---------- security


EDGES = [
    {"FROM_ROLE": "pp_agent", "TO_ROLE": None, "TO_USER": f"'agent_{i:04d}'@'%'"}
    for i in range(1, 4)
] + [
    {"FROM_ROLE": "root", "TO_ROLE": None, "TO_USER": "'root'@'%'"},
    {"FROM_ROLE": "db_admin", "TO_ROLE": None, "TO_USER": "'pp_dba'@'%'"},
    {"FROM_ROLE": "pp_finance", "TO_ROLE": "pp_finance_admin", "TO_USER": None},
]


def grant(who, priv="SELECT", obj="sv_my_earnings", typ="VIEW", db="pp_secure", grantable="NO"):
    return {
        "GRANTEE": who,
        "OBJECT_CATALOG": None,
        "OBJECT_DATABASE": db,
        "OBJECT_NAME": obj,
        "OBJECT_TYPE": typ,
        "PRIVILEGE_TYPE": priv,
        "IS_GRANTABLE": grantable,
    }


ROLE_GRANTS = [grant("pp_agent")]
USER_GRANTS = [grant("'pp_mcp_gateway'@'%'", "IMPERSONATE", "'agent_0001'@'%'", "USER", None)]


def base():
    return c.privilege_baseline(EDGES, ROLE_GRANTS, USER_GRANTS)


def test_baseline_summarizes_agents_and_the_gateway():
    b = base()
    assert b["agents_by_role"] == {"pp_agent": 3} and b["gateway_impersonates_agents"] == 1
    assert b["user_grants"] == [] and "root -> user root" in b["role_edges"]
    assert c.privilege_drift(b, b).status == "ok"


@pytest.mark.parametrize(
    ("edges", "roles", "users", "expect"),
    [
        (
            [{"FROM_ROLE": "pp_finance", "TO_ROLE": None, "TO_USER": "'agent_0002'@'%'"}],
            [],
            [],
            "agents hold other roles",
        ),
        (
            [{"FROM_ROLE": "user_admin", "TO_ROLE": None, "TO_USER": "'pp_loader'@'%'"}],
            [],
            [],
            "admin role",
        ),
        (
            [],
            [grant("pp_agent", obj="sv_fin_earnings")],
            [],
            "new: pp_agent: SELECT ON VIEW pp_secure.sv_fin_earnings",
        ),
        ([], [grant("pp_auditor", grantable="YES")], [], "grantable"),
        (
            [],
            [],
            [grant("'pp_mcp_gateway'@'%'", "IMPERSONATE", "'root'@'%'", "USER", None)],
            "new: pp_mcp_gateway: IMPERSONATE",
        ),
        (  # one agent may act as another: a cross-agent read (T02)
            [],
            [],
            [grant("'agent_0001'@'%'", "IMPERSONATE", "'agent_0002'@'%'", "USER", None)],
            "new: agent_0001: IMPERSONATE",
        ),
        (  # an admin role nested in a role is not only a baseline difference
            [{"FROM_ROLE": "user_admin", "TO_ROLE": "pp_finance", "TO_USER": None}],
            [],
            [],
            "admin role inside a role",
        ),
    ],
)
def test_privilege_drift_fails_on_every_widening(edges, roles, users, expect):
    live = c.privilege_baseline(EDGES + edges, ROLE_GRANTS + roles, USER_GRANTS + users)
    r = c.privilege_drift(live, base())
    assert r.status == "fail" and any(line.startswith(expect) for line in r.lines), r.lines


def test_the_gateway_acting_for_more_agents_fails():
    live = c.privilege_baseline(EDGES, ROLE_GRANTS, USER_GRANTS)
    b = base() | {"gateway_impersonates_agents": 0}
    r = c.privilege_drift(live, b)
    assert r.status == "fail" and any("the gateway may act as" in x for x in r.lines), r.lines


def test_a_removed_grant_warns_and_no_baseline_is_unknown():
    live = c.privilege_baseline(EDGES, [], USER_GRANTS)
    assert c.privilege_drift(live, base()).status == "warn"
    assert c.privilege_drift(base(), None).status == "unknown"


def test_no_baseline_does_not_hide_a_real_fail():
    live = c.privilege_baseline(
        EDGES + [{"FROM_ROLE": "pp_finance", "TO_ROLE": None, "TO_USER": "'agent_0002'@'%'"}],
        ROLE_GRANTS,
        USER_GRANTS,
    )
    r = c.privilege_drift(live, None)
    assert r.status == "fail" and any("agents hold other roles" in x for x in r.lines)


def test_the_committed_baseline_has_no_widening():
    import json

    b = json.loads((ROOT / "health" / "privilege_baseline.json").read_text())
    assert c.privilege_drift(b, b).status == "ok"
    assert b["agents_by_role"] == {"pp_agent": 300} and b["user_grants"] == []
    assert all(
        g.startswith("pp_agent: SELECT ON VIEW pp_secure.sv_my_")
        for g in b["role_grants"]
        if g.startswith("pp_agent:")
    )


def test_root_logins():
    assert c.root_logins([{"client": "127.0.0.1", "n": 3}]).status == "ok"
    assert c.root_logins([{"client": "127.0.0.1", "n": 3063}]).status == "warn"
    assert c.root_logins([{"client": "10.0.0.7", "n": 1}]).status == "fail"


def test_watcher_alerts_and_denied_attempts():
    open_ = [{"rule_id": "R2", "verdict": "suspected", "n": 1}]
    assert c.watcher_alerts([], None).status == "ok"
    assert c.watcher_alerts(open_, None).status == "warn"
    assert (
        c.watcher_alerts([{"rule_id": "R4", "verdict": "confirmed", "n": 1}], None).status == "fail"
    )
    assert c.denied_attempts(open_).status == "warn"
    assert c.denied_attempts([{"rule_id": "R2", "verdict": "confirmed", "n": 1}]).status == "fail"
    assert c.failed_logins([], [{"rule_id": "R1", "verdict": "suspected", "n": 1}]).status == "warn"


def test_password_and_ports():
    assert c.password_in_audit(0).status == "ok" and c.password_in_audit(1).status == "fail"
    assert c.published_ports([("sr", "127.0.0.1:9030->9030/tcp")]).status == "ok"
    assert c.published_ports([("db", "0.0.0.0:5433->5432/tcp")]).status == "fail"
    assert c.published_ports(None).status == "unknown"
    assert c.published_ports([]).status == "unknown"  # no container of ours: not "0 open"


def test_silence_is_not_health():
    assert c.ai_outcomes([]).status == "warn"
    assert c.nodes_and_disk({"x": []}, {"y": []}).status in ("unknown", "fail")


@pytest.mark.parametrize(
    "stmt",
    [
        "CREATE USER x IDENTIFIED BY 'hunter22x'",
        "SET PASSWORD = PASSWORD('abc')",
        "set password='abc'",
        "CREATE USER x IDENTIFIED WITH mysql_native_password BY 'abc'",
        'CREATE USER x IDENTIFIED BY "abc"',
        'CREATE EXTERNAL CATALOG c PROPERTIES ("password" = "abc")',
        "CREATE ROUTINE LOAD j PROPERTIES ('property.sasl.password' = 'abc')",
    ],
)
def test_clear_password_pattern_finds_a_password(stmt):
    assert re.search(PARAMS["clear_password"], stmt.lower())


@pytest.mark.parametrize(
    "stmt",
    [
        "SET PASSWORD FOR 'agent_0055'@'%' = PASSWORD('***')",
        "CREATE USER x IDENTIFIED BY '***'",
        "SELECT 1",
    ],
)
def test_masked_passwords_do_not_count(stmt):
    assert not re.search(PARAMS["clear_password"], stmt.lower())


def test_acted_for():
    ok = [{"person": "agent_0054", "calls": 10, "not_in_audit": 0, "ran_as_someone_else": 0}]
    assert c.acted_for(ok).status == "ok"
    assert c.acted_for([dict(ok[0], ran_as_someone_else=1)]).status == "fail"
    assert c.acted_for([dict(ok[0], not_in_audit=1)]).status == "warn"


# ---------- the recommendation and the page


def r(id_, area, status):
    return c.Result(id_, area, id_, status, "v", "t", "s")


def test_recommendation_order_fail_then_security_first():
    results = [
        r("H1", "health", "fail"),
        r("S2", "security", "warn"),
        r("Q1", "quiet", "fail"),
        r("S1", "security", "fail"),
    ]
    assert c.recommendation(results).id == "S1"
    assert c.recommendation([r("H6", "health", "warn"), r("S2", "security", "warn")]).id == "S2"
    assert c.recommendation([r("H1", "health", "ok")]) is None
    # unknown beats warn: a source we cannot read may hide a fail (runbook section 5)
    assert c.recommendation([r("S1", "security", "unknown"), r("H6", "health", "warn")]).id == "S1"


def test_every_check_has_advice_and_every_control_a_check():
    ids = {
        "H1",
        "H2",
        "H3",
        "H4",
        "H5",
        "H6",
        "Q1",
        "Q2",
        "Q3",
        "S1",
        "S2",
        "S3",
        "S4",
        "S5",
        "S6",
        "S7",
        "A1",
    }
    assert set(c.ADVICE) == ids
    assert {cid for _, cid, _ in CONTROLS} <= ids
    for _, _, doc in CONTROLS:
        assert (ROOT / doc.split("#")[0]).exists(), doc


def test_render_one_page_with_the_recommendation_and_controls():
    results = [
        r(i, a, "ok")
        for i, a in [
            ("H1", "health"),
            ("H2", "health"),
            ("Q1", "quiet"),
            ("Q2", "quiet"),
            ("S1", "security"),
            ("S2", "security"),
            ("S5", "security"),
            ("S6", "security"),
            ("S7", "security"),
            ("A1", "security"),
        ]
    ]
    results[5] = c.Result(
        "S2", "security", "root used for daily work", "warn", "3,063 root logins", "t", "s"
    )
    page = render(results, NOW)
    assert page.startswith("# Weekly health check: 2026-W50")
    assert "**S2 root used for daily work (warn):**" in page and c.ADVICE["S2"] in page
    assert "## Evidence for every control" in page and page.count("\n") < 120


# ---------- the SQL reads only metadata and logs


ALLOWED = {
    "information_schema.routine_load_jobs",
    "information_schema.materialized_views",
    "information_schema.tasks",
    "information_schema.task_runs",
    "starrocks_audit_db__.starrocks_audit_tbl__",
    "pp_ai.ai_tool_calls",
    "pp_ai.ai_answers",
    "pp_watch.v_open_alerts",
    "sys.role_edges",
    "sys.grants_to_roles",
    "sys.grants_to_users",
}


@pytest.mark.parametrize(
    "path", sorted((ROOT / "sql" / "health").glob("*.sql")), ids=lambda p: p.stem
)
def test_health_sql_reads_only_metadata_and_logs(path):
    sql = re.sub(r"--[^\n]*", "", path.read_text()).lower()
    tables = set(re.findall(r"\b(?:from|join)\s+([a-z_]+\.[a-z_]+)", sql))
    assert tables and tables <= ALLOWED, tables - ALLOWED
    assert not re.search(
        r"\b(insert|update|delete|drop|alter|grant|create|truncate|refresh)\b", sql
    )
    assert not re.search(r"%(?!\(\w+\)s)", path.read_text()), "a bare % breaks pyformat"
    assert set(re.findall(r"%\((\w+)\)s", path.read_text())) <= set(PARAMS) | {
        "start",
        "end",
        "now",
        "settled",
    }


# ---------- no data value on the page (AI review of PR 46)


def shape(stmt: str) -> str:
    """What sql/health/slow_queries.sql does, in Python (RE2 and re share this syntax)."""
    s = re.sub(PARAMS["literal"], "?", stmt.lower()[:400])
    return re.sub(PARAMS["number"], "N", s)


@pytest.mark.parametrize("stmt", [
    "SELECT * FROM v WHERE merchant_name = 'Acme Payments Holdings'",
    "SELECT * FROM v WHERE merchant_name = \"Acme Payments Holdings\"",
    "SELECT * FROM v WHERE merchant_name = 'Acme\\'s Payments Holdings'",
    "SELECT * FROM v WHERE h = 0xacbeef",
    "SELECT * FROM v WHERE " + "x = 1 AND " * 38 + "merchant_name = 'Acme Payments Holdings'",
])  # fmt: skip
def test_slow_query_shapes_hide_literals_even_when_cut_off(stmt):
    """The third statement is cut at 400 characters inside the literal: no closing quote."""
    out = shape(stmt)
    assert "acme" not in out and "holdings" not in out and "beef" not in out, out


def test_numbers_become_n():
    assert shape("SELECT 1 FROM v WHERE id = 4111") == "select N from v where id = N"


def test_canaries_match_whatever_the_case():
    assert canary_hits("| `select ... acme payments holdings` |", {"Acme Payments Holdings"})
    assert not canary_hits("| nothing here |", {"Acme Payments Holdings"})


def test_failed_login_names_that_could_be_passwords_are_not_shown():
    r = c.failed_logins([{"user": "agent_0054", "n": 3}, {"user": "Tr0ub4dor&3", "n": 1}], [])
    assert "agent_0054: 3" in r.lines and "(another name): 1" in r.lines
    assert not any("Tr0ub4dor" in line for line in r.lines)


def test_free_text_from_the_system_has_its_quoted_parts_masked():
    rows = healthy_jobs()[1:] + [job(c.EXPECTED_JOBS[0], "PAUSED", why="row 'Acme 4111' rejected")]
    assert not any("Acme" in line for line in c.routine_load(rows).lines)
