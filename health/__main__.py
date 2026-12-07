"""Weekly account health check (card 7.1).

    make health                         the report for this week into docs/health/
    make health ARGS=--write-baseline   save today's privileges as the reviewed baseline
    uv run python -m health --now 2026-12-07T05:00:00 --no-write   (a test at another time)

The customer's DBA runs this. It connects as pp_health, which reads no data table, secure view
or MV row (sql/17_health.sql), and the FE and BE /metrics endpoints. It does read statement text
in the audit log, which can hold literals: the SQL masks every string literal (closed or cut off),
double-quoted string and number before a shape leaves the database. Before anything is written
the page is redacted like the 7.2 evidence pack and checked against canaries (merchant names,
agents' names, case ignored) from the source files on the DBA's host: one hit and nothing is
written. No API calls.
"""

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import yaml

from health import checks as c
from watcher.db import connect

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql" / "health"
OUT = ROOT / "docs" / "health"
RESULTS = ROOT / "evals" / "results"
BASELINE = Path(__file__).with_name("privilege_baseline.json")
HEALTH_USER = "pp_health"
COMPOSE_PROJECT = yaml.safe_load((ROOT / "compose.yaml").read_text())["name"]  # pennyperfect
FE_METRICS = "http://127.0.0.1:8030/metrics"
BE_METRICS = "http://127.0.0.1:8040/metrics"
SHARED = yaml.safe_load((ROOT / "watcher" / "rules.yaml").read_text())["shared"]
PARAMS = {
    "suppress_channels": SHARED["suppress_channels"],
    # Operations, not people: their statements are not "query errors" or "slow queries".
    "service_users": "^(root|pp_loader|pp_audit_loader|pp_watcher|pp_health|pp_dba)$",
    # Closed or cut off: left(stmt, 400) can end inside a literal (AI review of PR 46).
    # Escaped quotes inside count; hex goes too (0xdeadbeef would leave "xdeadbeef").
    "literal": r"'(?:[^'\\]|\\.)*'?|\"(?:[^\"\\]|\\.)*\"?|0x[0-9a-f]+",
    "number": r"[0-9]+",
    "min_runs": 20,
    # A literal after IDENTIFIED BY / PASSWORD( / PASSWORD = that is not StarRocks' *** mask.
    # Also IDENTIFIED WITH <plugin> BY, double quotes, and "password" = "..." in PROPERTIES
    # (catalogs, Routine Load: sasl.password).
    "clear_password": (
        r"(identified\s+(with\s+\S+\s+)?by|password\s*\(|password[\"']?\s*=)\s*['\"][^*'\"]"
    ),
}

_spec = importlib.util.spec_from_file_location(
    "evidence_pack", ROOT / "scripts" / "evidence_pack.py"
)
_ep = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ep)


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def rows(conn, name: str, **params) -> list[dict]:
    sql = (SQL / f"{name}.sql").read_text()
    names = set(re.findall(r"%\((\w+)\)s", sql))
    cur = conn.cursor(dictionary=True)
    cur.execute(sql, {k: v for k, v in (PARAMS | params).items() if k in names})
    out = cur.fetchall()
    cur.close()
    return out


_METRIC = re.compile(r"^([a-zA-Z_:][\w:]*)(\{([^}]*)\})?\s+(\S+)")
_LABEL = re.compile(r'(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"')


def parse_metrics(text: str) -> dict[str, list[tuple[dict, float]]]:
    """Prometheus text format -> name -> [(labels, value)]."""
    out: dict[str, list[tuple[dict, float]]] = {}
    for line in text.splitlines():
        m = _METRIC.match(line)
        if not m or line.startswith("#"):
            continue
        try:
            value = float(m.group(4))
        except ValueError:
            continue
        out.setdefault(m.group(1), []).append((dict(_LABEL.findall(m.group(3) or "")), value))
    return out


def fetch_metrics(url: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310 (fixed http URL on this host)
            return parse_metrics(r.read().decode())
    except OSError:
        return {}


def docker_ports() -> list[tuple[str, str]] | None:
    docker = shutil.which("docker")
    if not docker:
        return None
    out = subprocess.run(  # noqa: S603 (resolved path, fixed args)
        # Only this project's containers: other projects on the same host are not this account.
        [
            docker,
            "ps",
            "--filter",
            f"label=com.docker.compose.project={COMPOSE_PROJECT}",
            "--format",
            "{{.Names}}\t{{.Ports}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        return None
    ports = []
    for line in out.stdout.splitlines():
        name, _, spec = line.partition("\t")
        ports += [(name, p.strip()) for p in spec.split(",") if "->" in p]
    return ports


def latest_demo() -> dict | None:
    files = sorted(RESULTS.glob("watch_demo_*.json"))
    if not files:
        return None
    d = json.loads(files[-1].read_text())
    d["when"] = files[-1].stem.removeprefix("watch_demo_")
    return d


def canaries() -> set[str]:
    """Merchant names and agents' names from the generated source files on this host (never sent
    anywhere). Short names are left out: they would match ordinary words."""
    import duckdb

    out: set[str] = set()
    con = duckdb.connect()
    for f in (ROOT / "data").glob("*/dim_merchant.parquet"):
        out |= {r[0] for r in con.execute(f"SELECT DISTINCT merchant_name FROM '{f}'").fetchall()}  # noqa: S608
    for f in (ROOT / "data").glob("*/dim_agent.parquet"):
        out |= {r[0] for r in con.execute(f"SELECT DISTINCT agent_name FROM '{f}'").fetchall()}  # noqa: S608
    return {x for x in out if x and len(x) >= 8}


def canary_hits(page: str, names: set[str]) -> list[str]:
    """Data values found in the page, case ignored (shapes are lower case): if any, nothing is
    written."""
    low = page.lower()
    return sorted(x for x in names if x.lower() in low)


def collect(now: datetime) -> tuple[list[c.Result], dict]:
    start, end = c.week_window(now)
    settled = now.replace(microsecond=0) - c.timedelta(minutes=5)  # the loaders lag up to a minute
    conn = connect(HEALTH_USER)
    fe, be = fetch_metrics(FE_METRICS), fetch_metrics(BE_METRICS)
    out: list[c.Result] = []

    def run(id_, area, title, source, fn):
        try:
            out.append(fn())
        except Exception as e:  # noqa: BLE001 (a source that fails is shown as unknown, never ok)
            out.append(c.unknown(id_, area, title, source, e))

    alerts: list[dict] = []
    try:
        alerts = rows(conn, "watcher_alerts")
    except Exception:  # noqa: BLE001, S110 (S3, S4, S5 then say unknown through their own read)
        alerts = None
    priv_now: dict = {}

    def privileges():
        nonlocal priv_now
        priv_now = c.privilege_baseline(
            rows(conn, "role_edges"), rows(conn, "grants_to_roles"), rows(conn, "grants_to_users")
        )
        base = json.loads(BASELINE.read_text()) if BASELINE.exists() else None
        return c.privilege_drift(priv_now, base)

    def need_alerts():
        if alerts is None:
            raise RuntimeError("pp_watch.v_open_alerts could not be read")
        return alerts

    run(
        "H1",
        "health",
        "Routine Load jobs",
        "routine_load_jobs",
        lambda: c.routine_load(rows(conn, "routine_load")),
    )
    run(
        "H2",
        "health",
        "MV refresh",
        "materialized_views",
        lambda: c.mv_refresh(
            rows(conn, "mv_refresh"), rows(conn, "task_runs_failed", start=start), now
        ),
    )
    run("H3", "health", "Compaction and versions", "/metrics", lambda: c.compaction(fe, be))
    run("H4", "health", "Nodes and disk", "/metrics", lambda: c.nodes_and_disk(fe, be))
    run(
        "H5",
        "health",
        "Query errors",
        "audit table",
        lambda: c.query_errors(rows(conn, "query_errors", start=start, end=end)[0]),
    )
    run(
        "H6",
        "health",
        "Slowest query shapes",
        "audit table",
        lambda: c.slow_queries(rows(conn, "slow_queries", start=start, end=end)),
    )
    run(
        "Q1",
        "quiet",
        "Audit log is loading",
        "audit table",
        lambda: c.audit_fresh(rows(conn, "audit_fresh", now=now)[0]["newest"], now),
    )
    run(
        "Q2",
        "quiet",
        "AI call log is loading",
        "pp_ai.ai_tool_calls",
        lambda: c.ai_log_fresh(**_pair(rows(conn, "ai_log_fresh", now=now)[0]), now=now),
    )
    run(
        "Q3",
        "quiet",
        "AI answers that failed",
        "pp_ai.ai_answers",
        lambda: c.ai_outcomes(rows(conn, "ai_outcomes", start=start, end=end)),
    )
    run("S1", "security", "Privileges match the baseline", "sys", privileges)
    run(
        "S2",
        "security",
        "root used for daily work",
        "audit table",
        lambda: c.root_logins(rows(conn, "root_logins", start=start, end=end)),
    )
    run(
        "S3",
        "security",
        "Failed logins",
        "audit table",
        lambda: c.failed_logins(rows(conn, "failed_logins", start=start, end=end), need_alerts()),
    )
    run(
        "S4",
        "security",
        "Access outside the role",
        "v_open_alerts",
        lambda: c.denied_attempts(need_alerts()),
    )
    run(
        "S5",
        "security",
        "Open security alerts",
        "v_open_alerts",
        lambda: c.watcher_alerts(need_alerts(), latest_demo()),
    )
    run(
        "S6",
        "security",
        "No password in the audit log",
        "audit table",
        lambda: c.password_in_audit(
            int(rows(conn, "password_in_audit", start=start, end=end)[0]["n"])
        ),
    )
    run(
        "S7",
        "security",
        "Ports open only on this host",
        "docker ps",
        lambda: c.published_ports(docker_ports()),
    )
    run(
        "A1",
        "security",
        "Who the AI acted for",
        "pp_ai.ai_tool_calls",
        lambda: c.acted_for(rows(conn, "acted_for", start=start, settled=settled)),
    )
    conn.close()
    return out, priv_now


def _pair(r: dict) -> dict:
    return {"calls": r["calls_newest"], "answers": r["answers_newest"]}


# The controls this account claims, and the check that proves each one today (Santander IND3311:
# "the registry reads these sources, it does not trust attestations").
CONTROLS = [
    ("Agents read only their own rows, through four views", "S1", "docs/security-model.md"),
    ("The AI acts only as the person who asked", "A1", "docs/ai-agent.md"),
    ("Every statement is in the audit log", "Q1", "docs/security-model.md#audit"),
    ("Every AI tool call is logged", "Q2", "docs/ai-agent.md"),
    ("Root is kept for users and grants", "S2", "docs/security-model.md"),
    ("Passwords never reach a log", "S6", "docs/security-model.md#audit"),
    ("The cluster is reachable only from this host", "S7", "compose.yaml"),
    ("Every security alert is reviewed", "S5", "docs/runbook.md"),
    ("Money reports are current", "H2", "docs/reports.md"),
    ("Live transactions keep loading", "H1", "docs/runbook.md"),
]
ICON = {"ok": "ok", "warn": "**warn**", "fail": "**FAIL**", "unknown": "unknown"}


def render(results: list[c.Result], now: datetime) -> str:
    year, week, _ = now.isocalendar()
    by_id = {r.id: r for r in results}
    rec = c.recommendation(results)
    counts = {s: sum(1 for r in results if r.status == s) for s in c.STATUSES}
    out = [
        f"# Weekly health check: {year}-W{week:02d}",
        "",
        f"PennyPerfect on StarRocks 4.1.8, local cluster. Generated by `make health` on "
        f"{now:%Y-%m-%d %H:%M} UTC for the 7 days before. Read as `pp_health` (metadata, metrics "
        f"and logs; no data table or view) and the FE and BE `/metrics` endpoints. Card 7.1.",
        "",
        f"**{counts['ok']} ok, {counts['warn']} warn, {counts['fail']} fail, {counts['unknown']} "
        f"unknown.**",
        "",
        "## Recommendation",
        "",
    ]
    if rec:
        out += [f"**{rec.id} {rec.title} ({rec.status}):** {rec.value}. {c.ADVICE[rec.id]}", ""]
    else:
        out += ["Nothing to do this week: every check is ok.", ""]
    for area, heading in (
        ("security", "Security"),
        ("quiet", "Quiet failures"),
        ("health", "Health"),
    ):
        out += [
            f"## {heading}",
            "",
            "| | Check | Status | Today | Threshold |",
            "|---|---|---|---|---|",
        ]
        for r in results:
            if r.area == area:
                th = f"[{r.threshold}]({r.doc})" if r.doc and r.threshold else r.threshold
                out.append(f"| {r.id} | {r.title} | {ICON[r.status]} | {r.value} | {th} |")
        out.append("")
        for r in results:
            if r.area == area and r.lines:
                out += [f"**{r.id}**"] + [f"- {line}" for line in r.lines[:8]] + [""]
    out += [
        "## Evidence for every control",
        "",
        "Each control is proved by what the system says today, not by a document.",
        "",
        "| Control | Proved by | Today | Status |",
        "|---|---|---|---|",
    ]
    for control, cid, doc in CONTROLS:
        r = by_id[cid]
        out.append(
            f"| {control} ([claim]({'../../' + doc})) | {cid}: {r.source} | {r.value} | "
            f"{ICON[r.status]} |"
        )
    out += [
        "",
        "## How to read this",
        "",
        "- ok, warn, fail by the thresholds shown, from the StarRocks docs where one exists. "
        "`unknown` "
        "means a source could not be read; it is never counted as ok.",
        "- One recommendation, chosen by code: the worst check, security first. Runbook section "
        "5 says "
        "what to do for each check.",
        "- Statement text appears only as a shape: string literals as `?`, numbers as `N`.",
        "",
    ]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", help="UTC time to run as (tests), e.g. 2026-12-07T05:00:00")
    ap.add_argument("--no-write", action="store_true", help="print, write nothing")
    ap.add_argument(
        "--write-baseline", action="store_true", help="save today's privileges as the baseline"
    )
    args = ap.parse_args()
    now = datetime.fromisoformat(args.now) if args.now else utcnow()
    results, priv = collect(now)
    if args.write_baseline:
        if not priv or next(r for r in results if r.id == "S1").status == "unknown":
            print(
                "REFUSED: privileges could not be read; the baseline is unchanged", file=sys.stderr
            )
            return 1
        BASELINE.write_text(json.dumps(priv, indent=1) + "\n")
        print(f"baseline written: {BASELINE.relative_to(ROOT)} (review the diff before committing)")
        return 0
    page = _ep.tidy(_ep.redact_long_numbers(render(results, now)))
    names = canaries()
    if not names:  # no source files on this host: the guard would pass blind
        print(
            "REFUSED: no canaries (data/*/dim_*.parquet not found); nothing written",
            file=sys.stderr,
        )
        return 1
    hits = canary_hits(page, names)
    if hits:
        print(
            f"REFUSED: the page contains {len(hits)} data values (canaries); nothing written",
            file=sys.stderr,
        )
        return 1
    for r in results:
        print(f"{r.id:3} {r.status:7} {r.title:32} {r.value}")
    rec = c.recommendation(results)
    print(f"\nrecommendation: {rec.id} {rec.title}" if rec else "\nrecommendation: none")
    if args.no_write:
        return 0
    year, week, _ = now.isocalendar()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{year}-W{week:02d}.md"
    path.write_text(page)
    RESULTS.mkdir(parents=True, exist_ok=True)
    raw = json.dumps([r.__dict__ for r in results], default=str, indent=1)
    (RESULTS / f"health_{now:%Y%m%dT%H%M%S}.json").write_text(_ep.redact_long_numbers(raw))
    print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
