#!/usr/bin/env python3
"""Runs the product-feedback repro (card 8.1) and says whether it still reproduces.

    make feedback-repro      (needs make up; root through scripts/sr_sql.sh; no API cost)

The SQL is sql/feedback/mv_staleness_repro.sql: a small table, an async MV that refreshes once
an hour, two new rows. The MV is then behind its table, and information_schema still reads as
healthy. Everything happens in the scratch database pp_feedback_repro, dropped at the end even
when a step fails. When StarRocks adds a staleness column, this prints "fixed".
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
SQL = ROOT / "sql" / "feedback" / "mv_staleness_repro.sql"
# Words a future staleness column would likely use (the suggested fix names a few).
STALENESS_WORDS = ("BEHIND", "STALE", "PENDING_REFRESH", "TO_REFRESH")


def steps(text: str) -> dict[str, str]:
    """The "-- step: name" blocks of the repro file, in order."""
    parts = re.split(r"^-- step: (\w+)\s*$", text, flags=re.M)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}


def run(sql: str) -> list[list[str]]:
    p = subprocess.run(  # noqa: S603 (our script, SQL on stdin)
        [SR_SQL, "-B", "-N", "-r"], input=sql, capture_output=True, text=True, check=True
    )
    return [line.split("\t") for line in p.stdout.splitlines() if line]


def verdict(table_n: int, mv_n: int, state: str, rewrite: str, columns: list[str]) -> str:
    new = [c for c in columns if any(w in c.upper() for w in STALENESS_WORDS)]
    if new:
        return f"fixed: information_schema.materialized_views now has {', '.join(new)}"
    if mv_n < table_n and state in ("SUCCESS", "SKIPPED") and rewrite == "VALID":
        return "still reproduces: the MV is behind and nothing in information_schema says so"
    return "did not reproduce (check the output above)"


def main() -> int:
    s = steps(SQL.read_text())
    try:
        run(s["setup"])
        run(s["new_rows"])
        (table_n, mv_n), = run(s["counts"])  # fmt: skip
        (active, state, rewrite, confirmed), = run(s["metadata"])  # fmt: skip
        info = json.loads(run(s["debug_function"])[0][0])
        columns = [r[0] for r in run(s["columns"])]
    finally:
        run(s["cleanup"])
    print(f"December sales in the table: {table_n}; in the MV: {mv_n}")
    print(f"information_schema: IS_ACTIVE={active}, LAST_REFRESH_STATE={state}, "
          f"QUERY_REWRITE_STATUS={rewrite}, LAST_FRESHNESS_CONFIRMED_AT={confirmed}")  # fmt: skip
    print(f"inspect_mv_refresh_info: mvToRefreshPartitions={info.get('mvToRefreshPartitions')}")
    print(verdict(int(table_n), int(mv_n), state, rewrite, columns))
    print("scratch database pp_feedback_repro dropped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
