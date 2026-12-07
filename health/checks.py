"""The weekly health checks (card 7.1). Each check is a pure function from what was read to a
Result, so it is tested without a cluster (tests/test_health_check.py). health/__main__.py reads
the sources and calls them.

Status words: ok, warn, fail, unknown (a source could not be read: never shown as ok).
Thresholds come from the StarRocks docs (Latest-4.1), linked per check:
  ALERTS = Manage alerts, PROM = Prometheus and Grafana (the two disagree on compaction: we use
  the stricter one and link both).
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

DOCS = "https://docs.starrocks.io/docs"
ALERTS = f"{DOCS}/administration/management/monitoring/alert/"
PROM = f"{DOCS}/administration/management/monitoring/prometheus_grafana/"
ROLES = f"{DOCS}/administration/user_privs/authorization/user_privs/"
MV_DOC = f"{DOCS}/sql-reference/information_schema/materialized_views/"
RL_DOC = f"{DOCS}/sql-reference/information_schema/routine_load_jobs/"

STATUSES = ("ok", "warn", "unknown", "fail")  # worst last: a source we cannot read beats a warn
AREAS = ("security", "quiet", "health")  # the recommendation looks at security first

# The live jobs this account must have (sql/06, 14, 15). An old generation is STOPPED by design.
EXPECTED_MVS = ("pennyperfect.mv_merchant_month", "pennyperfect.mv_residual_commission")
EXPECTED_JOBS = ("pp_transactions_stream", "pp_ai_tool_calls_stream", "pp_ai_answers_stream")
ADMIN_ROLES = {"root", "db_admin", "user_admin", "cluster_admin", "security_admin"}
ADMIN_HOLDERS = {"root": {"root"}, "pp_dba": {"db_admin"}}  # who may hold an admin role
AGENT = re.compile(r"^'?agent_\d{4}'?(@'%')?$")


@dataclass
class Result:
    id: str
    area: str
    title: str
    status: str
    value: str
    threshold: str
    source: str
    doc: str = ""
    lines: list[str] = field(default_factory=list)  # extra lines shown under the table

    def __post_init__(self):
        if self.status not in STATUSES or self.area not in AREAS:
            raise ValueError(f"{self.id}: bad status {self.status!r} or area {self.area!r}")


def worst(*statuses: str) -> str:
    return max(statuses, key=STATUSES.index) if statuses else "ok"


def unknown(id_: str, area: str, title: str, source: str, error: Exception) -> Result:
    msg = masked(str(error).split("\n")[0])[:160]
    return Result(id_, area, title, "unknown", f"could not read: {msg}", "", source)


_QUOTED = re.compile(r"'[^']*'?|\"[^\"]*\"?")
KNOWN_USER = re.compile(
    r"^(agent_\d{4}|root|pp_[a-z_]+|finance_demo|finance_admin_demo|security_auditor_demo)$"
)


def masked(text: str | None) -> str:
    """Free text from the system (a job's pause reason, an MV error): quoted parts can be values."""
    return _QUOTED.sub("?", text or "")


def shown_user(name: str) -> str:
    """A failed login's user name as typed: a person may type a password there. Only names of the
    account's own user pattern are shown."""
    return name if KNOWN_USER.match(name or "") else "(another name)"


def user_name(identity: str | None) -> str:
    """'agent_0054'@'%' -> agent_0054"""
    return (identity or "").split("@")[0].strip("'")


# ---------------------------------------------------------------- health


def routine_load(rows: list[dict]) -> Result:
    newest: dict[str, dict] = {}
    for r in rows:
        if r["NAME"] in EXPECTED_JOBS and (
            r["NAME"] not in newest or r["CREATE_TIME"] > newest[r["NAME"]]["CREATE_TIME"]
        ):
            newest[r["NAME"]] = r
    status, lines, max_lag, errors = "ok", [], 0, 0
    for name in EXPECTED_JOBS:
        r = newest.get(name)
        if r is None:
            status = worst(status, "fail")
            lines.append(f"{name}: missing")
            continue
        stats = json.loads(r["STATISTICS"] or "{}")
        lag = max((int(v) for v in json.loads(r["OFFSET_LAG"] or "{}").values()), default=0)
        max_lag, errors = max(max_lag, lag), errors + int(stats.get("errorRows", 0))
        if r["STATE"] in ("PAUSED", "CANCELLED", "STOPPED"):
            status = worst(status, "fail")
            why = masked(r["REASONS_OF_STATE_CHANGED"]).strip()[:120]
            lines.append(f"{name}: {r['STATE']}" + (f" ({why})" if why else ""))
        elif r["STATE"] != "RUNNING":
            status = worst(status, "warn")
            lines.append(f"{name}: {r['STATE']}")
        if int(stats.get("errorRows", 0)) > 0:
            status = worst(status, "warn")
            lines.append(f"{name}: {stats['errorRows']} rows rejected since the job started")
    if max_lag > 300_000:
        status = worst(status, "fail")
    running = sum(1 for n in EXPECTED_JOBS if newest.get(n, {}).get("STATE") == "RUNNING")
    return Result(
        "H1",
        "health",
        "Routine Load jobs",
        status,
        f"{running} / {len(EXPECTED_JOBS)} running, {errors} rows rejected, max lag {max_lag}",
        "all RUNNING; PAUSED > 0 fails; lag > 300000 fails",
        "information_schema.routine_load_jobs",
        ALERTS,
        lines,
    )


_EVERY = re.compile(r"EVERY\((\d+) (SECOND|MINUTE|HOUR|DAY)S?\)", re.I)
_UNIT = {"SECOND": 1, "MINUTE": 60, "HOUR": 3600, "DAY": 86400}


def schedule_seconds(schedule: str | None) -> int | None:
    m = _EVERY.search(schedule or "")
    return int(m.group(1)) * _UNIT[m.group(2).upper()] if m else None


def mv_refresh(mvs: list[dict], failed_runs: list[dict], now: datetime) -> Result:
    status, lines = "ok", []
    for m in mvs:
        name = f"{m['TABLE_SCHEMA']}.{m['TABLE_NAME']}"
        if str(m["IS_ACTIVE"]).lower() != "true":
            status = worst(status, "fail")
            lines.append(f"{name}: inactive ({m['INACTIVE_REASON'] or 'no reason given'})")
        if m["LAST_REFRESH_STATE"] == "FAILED":
            status = worst(status, "fail")
            lines.append(
                f"{name}: last refresh FAILED: {masked(m['LAST_REFRESH_ERROR_MESSAGE'])[:120]}"
            )
        every = schedule_seconds(m["SCHEDULE"])
        last = m["LAST_REFRESH_FINISHED_TIME"]
        # A scheduled MV runs every `every` seconds; SKIPPED means it ran and found nothing new.
        if every and last and (now - last).total_seconds() > 3 * every:
            status = worst(status, "fail")
            lines.append(
                f"{name}: no refresh for {int((now - last).total_seconds() // 60)} min "
                f"(scheduled every {every // 60} min)"
            )
    for r in failed_runs:
        status = worst(status, "warn")
        lines.append(
            f"{r['TASK_NAME']}: {r['n']} failed refreshes this week, last {r['last_failed']}"
        )
    missing = sorted(set(EXPECTED_MVS) - {f"{m['TABLE_SCHEMA']}.{m['TABLE_NAME']}" for m in mvs})
    for name in missing:
        status = worst(status, "fail")
        lines.append(f"{name}: not visible (dropped, or pp_health lost its REFRESH grant)")
    for m in mvs:
        every = schedule_seconds(m["SCHEDULE"])
        if every and m["LAST_REFRESH_FINISHED_TIME"]:
            age = int((now - m["LAST_REFRESH_FINISHED_TIME"]).total_seconds() // 60)
            lines.append(f"{m['TABLE_NAME']}: every {every // 60} min, last run {age} min ago")
        elif not every:
            lines.append(
                f"{m['TABLE_NAME']}: refreshes when its base table changes "
                "(staleness not visible without access to the base table)"
            )
    if not mvs:
        return Result(
            "H2",
            "health",
            "MV refresh",
            "unknown",
            "no MV visible",
            "",
            "information_schema.materialized_views",
        )
    return Result(
        "H2",
        "health",
        "MV refresh",
        status,
        f"{len(mvs)} MVs, {sum(1 for m in mvs if str(m['IS_ACTIVE']).lower() == 'true')} active, "
        f"{sum(r['n'] for r in failed_runs)} failed refreshes this week",
        "active; last refresh not FAILED; a scheduled MV ran within 3 intervals",
        "information_schema.materialized_views, tasks, task_runs",
        MV_DOC,
        lines,
    )


def metric(metrics: dict, name: str, **labels) -> list[float]:
    return [
        v for lab, v in metrics.get(name, []) if all(lab.get(k) == x for k, x in labels.items())
    ]


def compaction(fe: dict, be: dict) -> Result:
    score = max(metric(fe, "starrocks_fe_max_tablet_compaction_score"), default=None)
    rowsets = max(metric(be, "starrocks_be_max_tablet_rowset_num"), default=None)
    if score is None or rowsets is None:
        return Result(
            "H3",
            "health",
            "Compaction and versions",
            "unknown",
            "metric missing",
            "",
            "FE and BE /metrics",
        )
    status = "ok"
    if score > 800 or rowsets >= 1000:
        status = "fail"
    elif score > 100 or rowsets > 700:
        status = "warn"
    return Result(
        "H3",
        "health",
        "Compaction and versions",
        status,
        f"max compaction score {score:g}, max rowsets in a tablet {rowsets:g}",
        "score > 100 warns, > 800 fails; rowsets > 700 warns, 1000 = writes fail ('Too many "
        "versions')",
        "starrocks_fe_max_tablet_compaction_score, starrocks_be_max_tablet_rowset_num",
        ALERTS,
        [
            f"The two doc pages differ on the score (100 on Manage alerts, 800 on {PROM}); the "
            f"stricter one warns."
        ],
    )


def nodes_and_disk(fe: dict, be: dict) -> Result:
    if not fe or not be:
        return Result(
            "H4",
            "health",
            "Nodes and disk",
            "fail",
            "a /metrics endpoint did not answer",
            "",
            "FE :8030/metrics, BE :8040/metrics",
            ALERTS,
        )
    status, lines = "ok", []
    for t in ("fe_node_num", "be_node_num"):
        total = sum(metric(fe, "node_info", type=t, state="total"))
        alive = sum(metric(fe, "node_info", type=t, state="alive"))
        if alive < total:
            status = worst(status, "fail")
            lines.append(f"{t}: {alive:g} of {total:g} alive")
    used = []
    for lab, total in be.get("starrocks_be_disks_total_capacity", []):
        avail = metric(be, "starrocks_be_disks_avail_capacity", path=lab.get("path"))
        if avail and total:
            used.append(100 * (1 - avail[0] / total))
    if not used or not metric(fe, "node_info"):
        return Result(
            "H4",
            "health",
            "Nodes and disk",
            "unknown",
            "node or disk metrics missing",
            "",
            "node_info, starrocks_be_disks_*",
            ALERTS,
        )
    top = max(used)
    if top > 90:
        status = worst(status, "fail")
    elif top > 80:
        status = worst(status, "warn")
    fe_alive = sum(metric(fe, "node_info", type="fe_node_num", state="alive"))
    be_alive = sum(metric(fe, "node_info", type="be_node_num", state="alive"))
    return Result(
        "H4",
        "health",
        "Nodes and disk",
        status,
        f"FE alive {fe_alive:g}, BE alive {be_alive:g}, data disk {top:.0f}% used",
        "all nodes alive; disk > 80% warns, > 90% fails",
        "node_info, starrocks_be_disks_*",
        ALERTS,
        lines,
    )


def query_errors(row: dict) -> Result:
    total, errors = int(row["total"] or 0), int(row["errors"] or 0)
    rate = 100 * errors / total if total else 0.0
    status = "fail" if rate > 10 else "warn" if rate > 5 else "ok"
    return Result(
        "H5",
        "health",
        "Query errors",
        status,
        f"{errors:,} of {total:,} statements failed ({rate:.1f}%)",
        "> 5% warns (ours), > 10% fails (Manage alerts: query error rate)",
        "audit table, people and the AI gateway",
        ALERTS,
    )


def slow_queries(rows: list[dict]) -> Result:
    top = rows[0]["p95_ms"] if rows else 0
    lines = [
        f"p95 {r['p95_ms'] / 1000:.1f} s, max {r['max_ms'] / 1000:.1f} s, {r['n']:,} runs: "
        f"`{r['shape'][:110]}`"
        for r in rows
    ]
    return Result(
        "H6",
        "health",
        "Slowest query shapes",
        "warn" if top > 5000 else "ok",
        f"slowest p95 {top / 1000:.1f} s" if rows else "no repeated query",
        "p95 > 5 s warns",
        "audit table (literals ? and numbers N; the digest column is empty)",
        ALERTS,
        lines,
    )


# -------------------------------------------- quiet failures (Santander's lesson 5)


def audit_fresh(newest: datetime | None, now: datetime) -> Result:
    lag = (now - newest).total_seconds() if newest else None
    status = "fail" if lag is None or lag > 300 else "ok"
    return Result(
        "Q1",
        "quiet",
        "Audit log is loading",
        status,
        "no row in 24 h" if lag is None else f"newest row {lag:.0f} s old",
        "> 300 s fails (the loader flushes every 60 s)",
        "audit table, newest row",
        f"{DOCS}/administration/management/audit_loader/",
    )


def ai_log_fresh(calls: datetime | None, answers: datetime | None, now: datetime) -> Result:
    """Each answer that used a tool has tool calls, so the two AI logs move together. One loader
    stopping shows as one log falling behind the other. (Gateway queries without a call row are
    not a signal here: the load test and the security tests log in as the gateway directly.)
    Both stopping, or the backend not logging at all, shows in H1 and Q3."""
    if not calls and not answers:
        status, value = "ok", "no AI traffic in 24 h"
    elif not calls or not answers:
        status, value = "fail", f"{'tool calls' if not calls else 'answers'} log has no row in 24 h"
    else:
        gap = abs((calls - answers).total_seconds())
        behind = "answers" if calls > answers else "tool calls"
        status = "fail" if gap > 300 else "ok"
        value = f"newest tool call and newest answer {gap:.0f} s apart" + (
            f" ({behind} log behind)" if status == "fail" else ""
        )
    return Result(
        "Q2",
        "quiet",
        "AI logs are loading",
        status,
        value,
        "> 300 s apart fails (one loader stopped)",
        "pp_ai.ai_tool_calls vs pp_ai.ai_answers, newest rows",
    )


def ai_outcomes(rows: list[dict]) -> Result:
    by = {r["outcome"]: int(r["n"]) for r in rows}
    total = sum(by.values())
    bad = by.get("error", 0) + by.get("fallback", 0)
    rate = 100 * bad / total if total else 0.0
    status = "fail" if rate > 20 else "warn" if rate > 5 else "ok"
    if not total:
        status = "warn"  # silence is not health: the backend or its logging may be down
    detail = ", ".join(f"{k} {v:,}" for k, v in sorted(by.items(), key=lambda kv: -kv[1]))
    return Result(
        "Q3",
        "quiet",
        "AI answers that failed",
        status,
        f"{bad:,} of {total:,} answers error or fallback ({rate:.1f}%)"
        if total
        else "no answers this week (backend or its logging down?)",
        "> 5% warns, > 20% fails, none warns (an empty API credit shows here first)",
        "pp_ai.ai_answers outcome",
        "",
        [detail] if detail else [],
    )


# ---------------------------------------------------------------- security


def privilege_baseline(edges: list[dict], role_grants: list[dict], user_grants: list[dict]) -> dict:
    """What the account grants, in a stable shape. Agents and the gateway's IMPERSONATE on agents
    are summarized as counts, so the baseline does not list 300 users."""
    agents_roles: dict[str, int] = {}
    edge_set, agents = [], 0
    for e in edges:
        if e["TO_USER"] and AGENT.match(e["TO_USER"]):
            agents_roles[e["FROM_ROLE"]] = agents_roles.get(e["FROM_ROLE"], 0) + 1
            continue
        to = f"user {user_name(e['TO_USER'])}" if e["TO_USER"] else f"role {e['TO_ROLE']}"
        edge_set.append(f"{e['FROM_ROLE']} -> {to}")
    roles = sorted(
        {
            f"{g['GRANTEE']}: {g['PRIVILEGE_TYPE']} ON {g['OBJECT_TYPE']} "
            f"{g['OBJECT_DATABASE'] or '*'}.{g['OBJECT_NAME'] or '*'}"
            + (" WITH GRANT" if g["IS_GRANTABLE"] == "YES" else "")
            for g in role_grants
        }
    )
    users = []
    for g in user_grants:
        gateway = user_name(g["GRANTEE"]) == "pp_mcp_gateway"
        if gateway and g["PRIVILEGE_TYPE"] == "IMPERSONATE" and AGENT.match(g["OBJECT_NAME"] or ""):
            agents += 1
            continue
        users.append(
            f"{user_name(g['GRANTEE'])}: {g['PRIVILEGE_TYPE']} ON {g['OBJECT_TYPE']} "
            f"{g['OBJECT_DATABASE'] or '*'}.{g['OBJECT_NAME'] or '*'}"
            + (" WITH GRANT" if g["IS_GRANTABLE"] == "YES" else "")
        )
    return {
        "role_edges": sorted(edge_set),
        "role_grants": roles,
        "user_grants": sorted(users),
        "agents_by_role": dict(sorted(agents_roles.items())),
        "gateway_impersonates_agents": agents,
    }


def privilege_drift(now_: dict, baseline: dict | None) -> Result:
    status, lines = "ok", []
    for part in ("role_edges", "role_grants", "user_grants") if baseline is not None else ():
        live = set(now_[part])
        for item in sorted(live - set((baseline or {}).get(part, []))):
            status = "fail"
            lines.append(f"new: {item}")
        for item in sorted(set((baseline or {}).get(part, [])) - live):
            status = worst(status, "warn")
            lines.append(f"gone: {item}")
    # Invariants that hold whatever the baseline says.
    for item in now_["role_grants"] + now_["user_grants"]:
        if item.endswith("WITH GRANT"):
            status = "fail"
            lines.append(f"grantable: {item}")
    for edge in now_["role_edges"]:
        role, _, to = edge.partition(" -> ")
        who = to.removeprefix("user ")
        if (
            role in ADMIN_ROLES
            and to.startswith("user ")
            and role not in ADMIN_HOLDERS.get(who, set())
        ):
            status = "fail"
            lines.append(f"admin role: {edge}")
    for edge in now_["role_edges"]:
        role, _, to = edge.partition(" -> ")
        if role in ADMIN_ROLES and to.startswith("role "):
            status = "fail"
            lines.append(f"admin role inside a role: {edge}")
    if baseline is not None:
        was, now_n = (
            baseline.get("gateway_impersonates_agents", 0),
            now_["gateway_impersonates_agents"],
        )
        if now_n > was:
            status = "fail"
            lines.append(f"the gateway may act as {now_n} agents (baseline {was})")
        elif now_n < was:
            status = worst(status, "warn")
            lines.append(f"the gateway may act as {now_n} agents (baseline {was})")
    if set(now_["agents_by_role"]) - {"pp_agent"}:
        status = "fail"
        lines.append(f"agents hold other roles: {now_['agents_by_role']}")
    if baseline is None:  # keep any fail found above; add why the diff is missing
        status = worst(status, "unknown")
        lines.append("no baseline yet: make health ARGS=--write-baseline, then review it")
    agents = now_["agents_by_role"].get("pp_agent", 0)
    return Result(
        "S1",
        "security",
        "Privileges match the baseline",
        status,
        f"{len(now_['role_grants'])} role grants, {len(now_['role_edges'])} role links, "
        f"{agents} agents with pp_agent only"
        if status in ("ok", "unknown")
        else f"{len(lines)} differences",
        "same as health/privilege_baseline.json; no WITH GRANT; admin roles only root, pp_dba",
        "sys.role_edges, sys.grants_to_roles, sys.grants_to_users",
        ROLES,
        lines,
    )


def root_logins(rows: list[dict]) -> Result:
    total = sum(int(r["n"]) for r in rows)
    remote = [r for r in rows if r["client"] not in ("127.0.0.1", "localhost", "::1")]
    status = "fail" if remote else "warn" if total > 20 else "ok"
    return Result(
        "S2",
        "security",
        "root used for daily work",
        status,
        f"{total:,} root logins this week"
        + (f", {len(remote)} remote addresses" if remote else ""),
        "> 20 a week warns; any remote address fails",
        "audit table, connection rows",
        ROLES,
        [f"{r['client']}: {int(r['n']):,}" for r in rows[:3]],
    )


def failed_logins(rows: list[dict], alerts: list[dict]) -> Result:
    total = sum(int(r["n"]) for r in rows)
    r1 = sum(int(a["n"]) for a in alerts if a["rule_id"] == "R1")
    return Result(
        "S3",
        "security",
        "Failed logins",
        "warn" if r1 else "ok",
        f"{total:,} failed logins this week, {r1} open R1 alerts",
        "an open R1 alert (5 in 10 minutes) warns",
        "audit table; pp_watch.v_open_alerts (R1)",
        "",
        [f"{shown_user(r['user'])}: {int(r['n'])}" for r in rows[:5]],
    )


def denied_attempts(alerts: list[dict]) -> Result:
    r2 = [a for a in alerts if a["rule_id"] == "R2"]
    confirmed = sum(int(a["n"]) for a in r2 if a["verdict"] == "confirmed")
    n = sum(int(a["n"]) for a in r2)
    return Result(
        "S4",
        "security",
        "Access outside the role",
        "fail" if confirmed else "warn" if n else "ok",
        f"{n} open R2 alerts ({confirmed} confirmed)",
        "open warns; confirmed (data was read) fails",
        "pp_watch.v_open_alerts (R2; the audit table has no errorMessage, AuditLoader 5.0.0)",
    )


def watcher_alerts(alerts: list[dict], demo: dict | None) -> Result:
    by_verdict: dict[str, int] = {}
    for a in alerts:
        by_verdict[a["verdict"]] = by_verdict.get(a["verdict"], 0) + int(a["n"])
    n = sum(by_verdict.values())
    status = "fail" if by_verdict.get("confirmed") else "warn" if n else "ok"
    lines = []
    if demo:
        s = demo.get("summary", {})
        lines.append(
            f"Latest watch-demo ({demo.get('when', '?')}): AI explanations agree with the label "
            f"{s.get('agree_with_label')} / {s.get('alerts')}, passed the check "
            f"{s.get('explanations_passed_check')} / {s.get('alerts')}"
        )
    return Result(
        "S5",
        "security",
        "Open security alerts",
        status,
        f"{n} open"
        + (": " + ", ".join(f"{v} {k}" for k, v in sorted(by_verdict.items())) if n else ""),
        "open warns; confirmed fails",
        "pp_watch.v_open_alerts (card 6.1)",
        "",
        lines,
    )


def password_in_audit(n: int) -> Result:
    return Result(
        "S6",
        "security",
        "No password in the audit log",
        "fail" if n else "ok",
        f"{n} statements with a clear-text password",
        "any fails",
        "audit table (CREATE / ALTER USER, SET PASSWORD)",
    )


def published_ports(ports: list[tuple[str, str]] | None) -> Result:
    if ports is None:
        return Result(
            "S7",
            "security",
            "Ports open only on this host",
            "unknown",
            "docker not available",
            "",
            "docker ps",
        )
    if not ports:
        return Result(
            "S7",
            "security",
            "Ports open only on this host",
            "unknown",
            "no container of this project found",
            "",
            "docker ps",
        )
    open_ = [f"{c} {p}" for c, p in ports if not p.startswith(("127.0.0.1:", "[::1]:"))]
    return Result(
        "S7",
        "security",
        "Ports open only on this host",
        "fail" if open_ else "ok",
        f"{len(ports)} published ports, {len(open_)} on all interfaces",
        "any port on 0.0.0.0 fails",
        "docker ps (compose.yaml binds 127.0.0.1)",
        "",
        open_,
    )


def acted_for(rows: list[dict]) -> Result:
    calls = sum(int(r["calls"]) for r in rows)
    wrong = sum(int(r["ran_as_someone_else"]) for r in rows)
    missing = sum(int(r["not_in_audit"]) for r in rows)
    status = "fail" if wrong else "warn" if missing else "ok"
    lines = [f"{r['person']}: {int(r['calls']):,} calls" for r in rows[:30]]  # everyone, up to 30
    return Result(
        "A1",
        "security",
        "Who the AI acted for",
        status,
        f"{calls:,} tool calls for {len(rows)} people; {wrong} ran as someone else; {missing} not "
        f"in the audit log",
        "ran as someone else fails; missing from the audit log warns",
        "pp_ai.ai_tool_calls joined to the audit table by query id (sql/health/acted_for.sql)",
        "",
        lines,
    )


# ---------------------------------------------------------------- one recommendation

ADVICE = {
    "H1": (
        "Resume or recreate the stopped Routine Load job (runbook section 1), then run make "
        "stream-check."
    ),
    "H2": (
        "Look at the failed MV refresh (information_schema.task_runs ERROR_MESSAGE), fix it, "
        "refresh by hand, run make reconcile."
    ),
    "H3": (
        "Compaction is behind: look at load frequency (many small loads make versions) before "
        "raising compaction threads."
    ),
    "H4": "A node is down or the data disk is filling: bring the node back, then free or add disk.",
    "H5": (
        "Too many statements fail: group them by error code in the audit table and fix the top one."
    ),
    "H6": (
        "Profile the slowest query shape (the 7.2 evidence pack) and fix its table design or view."
    ),
    "Q1": (
        "The audit log stopped loading, so every security check is blind: re-run "
        "scripts/audit_setup.sh."
    ),
    "Q2": "The AI call log stopped loading: make ai-log-start, then make ai-log-check.",
    "Q3": (
        "The AI is failing quietly: check the API account (credit, key) and the agent's error log."
    ),
    "S1": (
        "A privilege changed outside the reviewed baseline: find who granted it in the audit "
        "log, revoke or review it."
    ),
    "S2": (
        "Stop using root for daily work: give scripts their own users (pp_dba, the loaders) and "
        "keep root for users and grants."
    ),
    "S3": "Look at the open R1 alert: lock the user if the address is unknown (runbook section 4).",
    "S4": (
        "Look at the open R2 alert: confirmed means a hole in the grants; run make security-test."
    ),
    "S5": (
        "Review and close the open security alerts with a reason (make watch-list, make "
        "watch-close)."
    ),
    "S6": (
        "A clear-text password reached the audit log: rotate it now and find the client that "
        "sent it."
    ),
    "S7": (
        "A port is open on all interfaces: bind it to 127.0.0.1 or put it behind the private "
        "network."
    ),
    "A1": (
        "The AI ran a query as the wrong person or unlogged: stop the gateway and run make "
        "ai-log-check."
    ),
}


def recommendation(results: list[Result]) -> Result | None:
    """The worst check: fail before warn before unknown; security before quiet failures before
    health; then the fixed order of the checks. None when everything is ok."""
    order = [r.id for r in results]
    bad = [r for r in results if r.status != "ok"]
    if not bad:
        return None
    return min(
        bad, key=lambda r: (-STATUSES.index(r.status), AREAS.index(r.area), order.index(r.id))
    )


def week_window(now: datetime) -> tuple[datetime, datetime]:
    return now - timedelta(days=7), now
