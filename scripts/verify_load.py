#!/usr/bin/env python3
"""Check a loaded data set against its Parquet files: row counts for every table, money per
month and type to the cent, and timestamps unchanged (no time-zone shift).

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


def sql(query: str) -> list[list[str]]:
    out = subprocess.run(
        [str(ROOT / "scripts" / "sr_sql.sh"), "-D", "pennyperfect", "-B", "-N", "-e", query],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line.split("\t") for line in out.splitlines()]


def main(name: str) -> int:
    data = ROOT / "data" / name
    failures = []

    def check(label, ours, theirs):
        ok = ours == theirs
        print(f"{'ok  ' if ok else 'FAIL'} {label}: parquet={ours} starrocks={theirs}")
        if not ok:
            failures.append(label)

    txns = pa.concat_tables(
        pq.read_table(f) for f in sorted((data / "transactions").glob("*.parquet"))
    )
    for table in [
        "dim_processor",
        "dim_pricing_plan",
        "dim_interchange",
        "dim_agent",
        "dim_merchant",
        "processor_residuals",
    ]:
        check(
            f"{table} rows",
            pq.read_table(data / f"{table}.parquet").num_rows,
            int(sql(f"SELECT count(*) FROM {table}")[0][0]),
        )
    check(
        "fact_transactions rows",
        txns.num_rows,
        int(sql("SELECT count(*) FROM fact_transactions")[0][0]),
    )

    # Money per month and type, to the cent.
    month = pc.strftime(txns["txn_date"], "%Y-%m")
    grouped = (
        pa.table({"m": month, "t": txns["txn_type"], "a": txns["amount_cents"]})
        .group_by(["m", "t"])
        .aggregate([("a", "sum"), ("a", "count")])
    )
    ours = {(r["m"], r["t"]): (r["a_sum"], r["a_count"]) for r in grouped.to_pylist()}
    theirs = {
        (m, t): (int(s), int(c))
        for m, t, s, c in sql(
            "SELECT date_format(txn_date, '%Y-%m'), txn_type, sum(amount_cents), count(*) "
            "FROM fact_transactions GROUP BY 1, 2"
        )
    }
    check("amount_cents by month and type", ours, theirs)

    res = pq.read_table(data / "processor_residuals.parquet")
    check(
        "processor residual cents total",
        pc.sum(res["residual_cents"]).as_py(),
        int(sql("SELECT sum(residual_cents) FROM processor_residuals")[0][0]),
    )

    # Timestamps: the latest transaction of every day keeps its exact UTC wall clock and date.
    latest = txns.group_by("txn_date").aggregate([("txn_ts", "max")])
    ours = sorted(
        (r["txn_date"].isoformat(), r["txn_ts_max"].strftime("%Y-%m-%d %H:%M:%S"))
        for r in latest.to_pylist()
    )
    theirs = sorted(
        (d, ts)
        for d, ts in sql("SELECT txn_date, max(txn_ts) FROM fact_transactions GROUP BY txn_date")
    )
    check(
        "latest timestamp of every day (no time-zone shift)",
        ours[:3] + ["..."],
        theirs[:3] + ["..."],
    )
    if ours != theirs:
        failures.append("timestamps")

    print("ALL CHECKS PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
