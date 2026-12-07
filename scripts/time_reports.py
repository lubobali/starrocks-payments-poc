#!/usr/bin/env python3
"""Success criterion 1, measured fresh: the 12-month reports, 10 runs each (card 8.2).

    make report-time      (needs make up and the loaded data; no API cost)

Each report runs once to warm up, then 10 times; the time is the mysql client's (-vvv, 0.01 s
steps, wall time, so a little more than the server's). The same residual report computed from the
fact table runs 3 times, to show what the MV saves. The first run is criterion 1 as the handoff
defines it (docs/onboarding/handoff.md): the secured path, as the finance user through its view.
The others run as root, like `make report`. All go through scripts/sr_sql.sh.
"""

import os
import re
import statistics
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
# (label, SQL file in sql/reports, runs, user; None = root)
REPORTS = [
    ("12-month residual, finance, secure view (from the MV)", "residual_12m_finance.sql", 10,
     "finance_demo"),
    ("12-month residual by month x processor, from the MV", "residual_12m_by_processor.sql", 10,
     None),
    ("12-month commission by agent, from the MV", "commission_12m_by_agent.sql", 10, None),
    ("the same residual report from fact_transactions", "residual_12m_from_base.sql", 3, None),
]  # fmt: skip
TARGET = 1.0


def timed(sql: str, user: str | None) -> float:
    p = subprocess.run(  # noqa: S603 (our script, SQL on stdin)
        # finance may not USE pennyperfect (it reads only its view); its SQL names the view in full
        [SR_SQL, "-vvv"] + ([] if user else ["-D", "pennyperfect"]),
        input=sql,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "SR_USER": user} if user else None,
    )
    times = [float(x) for x in re.findall(r"\((\d+\.\d+) sec\)", p.stdout)]
    if not times:
        raise RuntimeError("no timing in the client output")
    return times[-1]


def main() -> int:
    rows = subprocess.run(  # noqa: S603
        [SR_SQL, "-B", "-N", "-e", "SELECT COUNT(*) FROM pennyperfect.fact_transactions"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    print(f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC, {int(rows):,} rows in fact_transactions")
    ok = True
    for label, name, runs, user in REPORTS:
        sql = (ROOT / "sql" / "reports" / name).read_text()
        if "from the MV" not in label:  # else the optimizer answers it from the MV too
            sql = "SET enable_materialized_view_rewrite = false;\n" + sql
        timed(sql, user)
        xs = [timed(sql, user) for _ in range(runs)]
        med, worst = statistics.median(xs), max(xs)
        mv = "from the MV" in label
        flag = ("ok  " if worst < TARGET else "FAIL") if mv else "    "
        ok &= worst < TARGET or not mv
        print(f"{flag} {label} ({runs} runs): median {med:.2f} s, worst {worst:.2f} s")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
