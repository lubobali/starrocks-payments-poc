#!/usr/bin/env python3
"""Check a loaded data set against its Parquet files: row counts, money per month and type to the
cent, and timestamps unchanged (no time-zone shift).

Only the set's own dates and statement months are compared, so a history set loaded next to the
main set (make load-append) is checked on its own. Day files are read one at a time.

Usage: uv run python scripts/verify_load.py <data set name, e.g. sample>
Exit 1 on any difference.
"""

import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
STREAM_BASE = 1_000_000_000_000  # live stream rows (2.4) are not part of any data set


def sql(query: str) -> list[list[str]]:
    out = subprocess.run(
        [str(ROOT / "scripts" / "sr_sql.sh"), "-D", "pennyperfect", "-B", "-N", "-e", query],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line.split("\t") for line in out.splitlines()]


def parquet_side(data: Path):
    n, money, latest, first_day, last_day = 0, {}, [], None, None
    for f in sorted((data / "transactions").glob("*.parquet")):
        t = pq.read_table(f, columns=["txn_date", "txn_ts", "txn_type", "amount_cents"])
        n += t.num_rows
        month = pc.strftime(t["txn_date"], "%Y-%m")
        g = pa.table({"m": month, "t": t["txn_type"], "a": t["amount_cents"]}).group_by(["m", "t"])
        for r in g.aggregate([("a", "sum"), ("a", "count")]).to_pylist():
            s0, c0 = money.get((r["m"], r["t"]), (0, 0))
            money[(r["m"], r["t"])] = (s0 + r["a_sum"], c0 + r["a_count"])
        for r in t.group_by("txn_date").aggregate([("txn_ts", "max")]).to_pylist():
            day = r["txn_date"].isoformat()
            latest.append((day, r["txn_ts_max"].strftime("%Y-%m-%d %H:%M:%S")))
            first_day = min(first_day or day, day)
            last_day = max(last_day or day, day)
    return n, money, sorted(latest), first_day, last_day


def main(name: str) -> int:
    data = ROOT / "data" / name
    failures = []

    def check(label, ours, theirs):
        ok = ours == theirs
        print(f"{'ok  ' if ok else 'FAIL'} {label}: parquet={ours} starrocks={theirs}")
        if not ok:
            failures.append(label)

    for table in [
        "dim_processor",
        "dim_pricing_plan",
        "dim_interchange",
        "dim_agent",
        "dim_merchant",
    ]:
        check(
            f"{table} rows",
            pq.read_table(data / f"{table}.parquet").num_rows,
            int(sql(f"SELECT count(*) FROM {table}")[0][0]),
        )

    n, ours_money, ours_latest, d0, d1 = parquet_side(data)
    in_set = f"txn_date BETWEEN '{d0}' AND '{d1}' AND txn_id < {STREAM_BASE}"
    print(f"     set covers {d0} to {d1}")
    check(
        "fact_transactions rows",
        n,
        int(sql(f"SELECT count(*) FROM fact_transactions WHERE {in_set}")[0][0]),
    )
    theirs = {
        (m, t): (int(s), int(c))
        for m, t, s, c in sql(
            "SELECT date_format(txn_date, '%Y-%m'), txn_type, sum(amount_cents), count(*) "
            f"FROM fact_transactions WHERE {in_set} GROUP BY 1, 2"
        )
    }
    check("amount_cents by month and type", ours_money, theirs)

    res = pq.read_table(data / "processor_residuals.parquet")
    months = sorted(set(res["statement_month"].to_pylist()))
    in_months = ",".join(f"'{m}-01'" for m in months)
    check(
        f"processor_residuals rows ({months[0]} to {months[-1]})",
        res.num_rows,
        int(
            sql(f"SELECT count(*) FROM processor_residuals WHERE statement_month IN ({in_months})")[
                0
            ][0]
        ),
    )
    check(
        "processor residual cents total",
        pc.sum(res["residual_cents"]).as_py(),
        int(
            sql(
                "SELECT sum(residual_cents) FROM processor_residuals "
                f"WHERE statement_month IN ({in_months})"
            )[0][0]
        ),
    )

    theirs = sorted(
        (d, ts)
        for d, ts in sql(
            f"SELECT txn_date, max(txn_ts) FROM fact_transactions WHERE {in_set} GROUP BY txn_date"
        )
    )
    check(
        "latest timestamp of every day (no time-zone shift)",
        ours_latest[:2] + ["..."],
        theirs[:2] + ["..."],
    )
    if ours_latest != theirs:
        failures.append("timestamps")

    print("ALL CHECKS PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
