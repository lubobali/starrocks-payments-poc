#!/usr/bin/env python3
"""Evidence pack for a slow query: what a customer would send to support (card 7.2).

    uv run python scripts/evidence_pack.py --tile 01_today_so_far --agent agent_0054 \\
        --run benchmarks/results/<file>.json --out docs/support/evidence/7.2-before

The customer's DBA runs this. Support never logs in to the customer's cluster and never sees a
data value: the pack holds the query profile, EXPLAIN COSTS, the schema (DDL), table sizes, the
settings, the run's timings and an audit-log summary of the slow window.

What is removed, and why:
  * string literals in SQL text become '?' (an agent's user name in a predicate, a merchant name in
    a filter); dates stay, they show partition pruning and are not confidential;
  * column statistics in EXPLAIN COSTS: min and max become '?'. They are real values (the largest
    transaction amount, for example). Null fraction, row size and distinct count stay;
  * no query dump (/api/query_dump): it carries column min/max, and its default masking covers only
    database, table and column names (docs.starrocks.io/docs/faq/Dump_query/);
  * no result rows;
  * a number of 13 to 19 digits (a planner row estimate after a join, for example) is written in
    scientific notation (2.55E16), so it can never look like a card number to the PAN guard.
Before anything is written, the pack is checked against canaries read live: every merchant name,
every agent's display name, and every money value of 4 or more characters in the tile's own result
(columns ending in _cents; shorter numbers would match metrics everywhere). One hit and nothing is
written. Row counts do leave: every profile says how many rows each
step handled (support needs that to find the cause), so a COUNT(*) in the result shows up there.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SR_SQL = ROOT / "scripts" / "sr_sql.sh"
TILES = ROOT / "sql" / "dashboards" / "agent_home"
SAFE_AGENT = re.compile(r"agent_\d{4}")
SAFE_TILE = re.compile(r"\d{2}_[a-z0-9_]+")

# ---------- redaction (pure, tested in tests/test_evidence_pack.py) ----------

_LITERAL = re.compile(r"'(?:[^'\\]|\\.)*'")
_DQ_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
_DATE = re.compile(r"^'\d{4}-\d{2}-\d{2}( \d{2}:\d{2}:\d{2})?'$")
_STATS = re.compile(r"-->\[\s*[^,\]]+,\s*[^,\]]+,")


def redact_literals(text: str) -> str:
    """Every quoted string becomes '?', except a plain date or date-time."""
    return _LITERAL.sub(lambda m: m.group(0) if _DATE.match(m.group(0)) else "'?'", text)


def redact_sql(text: str) -> str:
    """A SQL statement: also double-quoted strings (StarRocks reads "x" as a string by default)."""
    return _DQ_LITERAL.sub('"?"', redact_literals(text))


def redact_stats(text: str) -> str:
    """`col-->[min, max, nulls, size, ndv]` keeps nulls, size and distinct count only."""
    return _STATS.sub("-->[?, ?,", text)


_LONG_NUMBER = re.compile(r"(?<![\w.])\d{13,19}(?![\w.])")


def redact_long_numbers(text: str) -> str:
    """13-19 digit numbers in scientific notation: never a possible card number in the pack."""
    return _LONG_NUMBER.sub(lambda m: f"{int(m.group(0)):.2E}".replace("E+", "E"), text)


def tidy(text: str) -> str:
    """No trailing spaces, one final newline (the repo's hooks would rewrite the files)."""
    return "\n".join(line.rstrip() for line in text.splitlines()).strip("\n") + "\n"


def redact(text: str) -> str:
    return redact_long_numbers(redact_stats(redact_literals(text)))


def unescape(field: str) -> str:
    """One field of `mysql -B` output back to text (it writes newline as \\n, backslash as \\\\)."""
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t", "0": ""}.get(m[1], m[1]), field)


def canary_hits(pack: dict[str, str], canaries: set[str]) -> list[str]:
    """`file: canary` for every canary found anywhere in the pack (whole words)."""
    hits = []
    for name, body in pack.items():
        for c in canaries:
            if c and re.search(rf"(?<![\w.-]){re.escape(c)}(?![\w.-])", body, re.IGNORECASE):
                hits.append(f"{name}: {c[:3]}...")
    return hits


def tile_sql(tile: str) -> str:
    lines = (TILES / f"{tile}.sql").read_text().splitlines()
    return "\n".join(x for x in lines if not x.lstrip().startswith("--")).strip().rstrip(";")


# ---------- collection (live) ----------


def sql(query: str, user: str = "", vertical: bool = False, header: bool = False) -> str:
    env = {"SR_USER": user} if user else {}
    import os

    out = subprocess.run(  # noqa: S603 - our own wrapper, SQL on stdin
        [str(SR_SQL), "-B"] + ([] if header else ["-N"]) + (["-E"] if vertical else []),
        input=query + ";\n", capture_output=True, text=True, timeout=300,
        env={**os.environ, **env},
    )  # fmt: skip
    if out.returncode != 0:
        raise SystemExit(f"query failed ({user or 'root'}): {out.stderr.strip()[:200]}")
    return out.stdout


def collect(tile: str, agent: str, run: dict) -> tuple[dict[str, str], set[str]]:
    q = tile_sql(tile)
    pack: dict[str, str] = {}

    # Profile and EXPLAIN COSTS, as the agent (an agent can read only its own profiles here).
    out = sql(f"SET enable_profile = true;\n{q};\nSELECT last_query_id()", user=agent, header=True)
    lines = out.strip().splitlines()
    # header line, result rows, then the header and value of last_query_id()
    query_id = lines[-1].strip()
    if lines[0].startswith("last_query_id"):  # the tile returned no rows: mysql prints no header
        columns, result = [], []
    else:
        columns, result = lines[0].split("\t"), lines[1:-2]
    if not re.fullmatch(r"[0-9a-f-]{36}", query_id):
        raise SystemExit("no query id")
    profile = unescape(sql(f"SELECT get_query_profile('{query_id}')", user=agent).strip())
    # Double-quoted strings: masked only in the statement line (the rest of the profile is JSON).
    profile = "\n".join(
        redact_sql(x) if x.lstrip().startswith("- Sql Statement:") else x
        for x in redact(profile).splitlines()
    )
    pack[f"profile_{tile}.txt"] = profile + "\n"
    explain = sql(f"EXPLAIN COSTS {q}", user=agent).splitlines()
    pack[f"explain_costs_{tile}.txt"] = redact("\n".join(unescape(x) for x in explain)) + "\n"

    # Schema: every object the tile reads, as the DBA.
    views = sorted(set(re.findall(r"pp_secure\.(sv_\w+)", q)))
    ddl = [sql(f"SHOW CREATE VIEW pp_secure.{v}").split("\t")[1] for v in views]
    for t in ("fact_transactions", "dim_agent", "mv_residual_commission"):
        kind = "MATERIALIZED VIEW" if t.startswith("mv_") else "TABLE"
        ddl.append(sql(f"SHOW CREATE {kind} pennyperfect.{t}").split("\t")[1])
    # DDL literals are schema logic ('active', 'sale'), not data: not masked, canary-checked.
    pack["schema.sql"] = "\n\n".join(unescape(d).strip() + ";" for d in ddl) + "\n"

    # Sizes: rows, partitions, tablets. Counts, not values.
    sizes = []
    for t in ("fact_transactions", "dim_agent", "mv_residual_commission"):
        rows = sql(f"SELECT COUNT(*) FROM pennyperfect.{t}").strip()
        parts = sql(f"SHOW PARTITIONS FROM pennyperfect.{t}").strip().splitlines()
        tablets = sum(
            int(p.split("\t")[9])
            for p in parts
            if len(p.split("\t")) > 9 and p.split("\t")[9].isdigit()
        )  # fmt: skip (column 9: Buckets)
        sizes.append(f"{t}\trows {rows}\tpartitions {len(parts)}\tbuckets {tablets}")
    pack["table_sizes.txt"] = "table\trows\tpartitions\tbuckets (sum over partitions)\n" + (
        "\n".join(sizes) + "\n"
    )

    # Settings that decide waiting and limits.
    pack["settings.txt"] = (
        sql("SHOW GLOBAL VARIABLES LIKE '%query_queue%'")
        + sql("ADMIN SHOW FRONTEND CONFIG LIKE '%query_queue_v2%'")
        + sql("SHOW RESOURCE GROUP rg_agents", vertical=True)
        + sql("SELECT current_version()")
    )

    # The run's timings (from scripts/load_test.py), without per-agent data.
    keep = ("label", "layer", "agents", "started", "ended", "dashboard", "tiles", "tile_errors",
            "finance_report", "starrocks_cpu_pct", "settings", "hardware", "data")  # fmt: skip
    pack["timings.json"] = json.dumps({k: run[k] for k in keep if k in run}, indent=1) + "\n"

    # Audit summary of the slow window, per statement fingerprint.
    start = datetime.fromisoformat(run["started"]).replace(tzinfo=None)
    # Runs before card 7.2 have no "ended": then the window is the start plus 2 minutes.
    ended = (
        run.get("ended")
        or (datetime.fromisoformat(run["started"]) + timedelta(minutes=2)).isoformat()
    )
    end = datetime.fromisoformat(ended).replace(tzinfo=None) + timedelta(seconds=5)
    audit = sql(
        "SELECT stmt, COUNT(*) AS queries, COUNT(DISTINCT user) AS users,"
        " SUM(state = 'EOF') AS ok, SUM(state = 'ERR') AS err,"
        " ROUND(percentile_approx(queryTime, 0.5)) AS p50_ms,"
        " ROUND(percentile_approx(queryTime, 0.95)) AS p95_ms,"
        " ROUND(AVG(scanRows)) AS avg_scan_rows, ROUND(AVG(pendingTimeMs)) AS avg_pending_ms,"
        " ROUND(AVG(cpuCostNs) / 1e6) AS avg_cpu_ms, MAX(errorCode) AS error_code,"
        " MAX(errorMessage) AS example_error"
        " FROM starrocks_audit_db__.starrocks_audit_tbl__"
        f" WHERE timestamp BETWEEN '{start:%Y-%m-%d %H:%M:%S}' AND '{end:%Y-%m-%d %H:%M:%S}'"
        " AND user LIKE 'agent\\\\_%' AND isQuery = 1"
        " GROUP BY stmt ORDER BY queries DESC LIMIT 20"
    )
    # Only the dashboard's own statements leave: an ad-hoc query in the same window could carry
    # values in its text (numbers are not masked), so it is left out, not redacted.
    tiles = {" ".join(tile_sql(t).split()) for t in (x.stem for x in TILES.glob("*.sql"))}
    # The same tiles before the card 7.2 fix (on the old view), so a "before" pack can be rebuilt.
    tiles |= {x.replace("sv_my_recent_transactions", "sv_my_transactions") for x in tiles}
    rows, skipped = [], 0
    for line in audit.splitlines():
        f = line.split("\t")
        stmt = " ".join(unescape(f[0]).split()).rstrip(";")
        if stmt not in tiles:
            skipped += 1
            continue
        f[0] = redact_sql(stmt)
        f[-1] = redact(re.sub(r"\d{6,}", "N", f[-1]))  # ids and quoted values in the error
        rows.append("\t".join(f))
    header = ("statement\tqueries\tusers\tok\terr\tp50_ms\tp95_ms\tavg_scan_rows\tavg_pending_ms"
              "\tavg_cpu_ms\terror_code\texample_error\n")  # fmt: skip
    note = f"# {skipped} other statement(s) in the window left out (not dashboard tiles)\n"
    pack["audit_summary.tsv"] = header + "\n".join(rows) + "\n" + note

    # Canaries: names and the tile's own result values must not be in the pack.
    canaries = set(sql("SELECT merchant_name FROM pennyperfect.dim_merchant").splitlines())
    canaries |= set(sql("SELECT agent_name FROM pennyperfect.dim_agent").splitlines())
    money = [i for i, c in enumerate(columns) if c.endswith("_cents")]
    canaries |= {row.split("\t")[i] for row in result for i in money if len(row.split("\t")) > i}
    canaries = {c for c in canaries if len(c) >= 4}
    return pack, canaries


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tile", required=True)
    ap.add_argument("--agent", required=True)
    ap.add_argument("--run", required=True, help="a scripts/load_test.py result file")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    if not SAFE_AGENT.fullmatch(a.agent) or not SAFE_TILE.fullmatch(a.tile):
        raise SystemExit("bad --agent or --tile")
    run = json.loads(Path(a.run).read_text())
    pack, canaries = collect(a.tile, a.agent, run)
    hits = canary_hits(pack, canaries)
    if hits:
        print(f"REFUSED: {len(hits)} real value(s) would leave in the pack: {hits[:5]}")
        return 1
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, body in pack.items():
        (out / name).write_text(tidy(redact_long_numbers(body)))
    print(f"OK: {len(pack)} files in {out}, {len(canaries)} canaries checked, none found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
