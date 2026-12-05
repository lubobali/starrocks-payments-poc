"""The materialized views must equal the generator's control totals for every merchant-month.

    uv run python scripts/verify_money.py full [history ...]

For each data set: every (month, merchant) line of control_totals.parquet against
mv_residual_commission: txn count, sales, refunds, chargebacks, fee, cost, net, residual,
commission. Plus: no transaction dropped by the MV joins, one agent per merchant-month, and the
overflow bounds from docs/money-rules.md. Exit 1 on any difference.
"""

import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
STREAM_BASE = 1_000_000_000_000
FIELDS = [
    "txn_count", "sales_cents", "refunds_cents", "chargebacks_cents", "merchant_fee_cents",
    "processor_cost_cents", "net_cents", "residual_cents", "commission_cents",
]  # fmt: skip
MAX_AMOUNT_CENTS = 10**9  # one transaction: $10M (bounds: docs/money-rules.md)
MAX_NET_CENTS = 10**12  # one merchant-month


def sql(query: str) -> list[list[str]]:
    out = subprocess.run(
        [str(ROOT / "scripts" / "sr_sql.sh"), "-D", "pennyperfect", "-B", "-N", "-e", query],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return [line.split("\t") for line in out.splitlines()]


def main(sets: list[str]) -> int:
    failures = []

    def check(label, ok, detail=""):
        print(f"{'ok  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")
        if not ok:
            failures.append(label)

    for name in sets:
        ct = pq.read_table(ROOT / "data" / name / "control_totals.parquet").to_pylist()
        months = sorted({r["month"] for r in ct})
        ours = {(r["month"], r["merchant_id"]): tuple(r[f] for f in FIELDS) for r in ct}
        in_months = ",".join(f"'{m}-01'" for m in months)
        theirs = {
            (m, int(mid)): tuple(int(v) for v in vals)
            for m, mid, *vals in sql(
                f"SELECT date_format(month_start, '%Y-%m'), merchant_id, {', '.join(FIELDS)} "
                f"FROM mv_residual_commission WHERE month_start IN ({in_months})"
            )
        }
        diff = [k for k in ours.keys() | theirs.keys() if ours.get(k) != theirs.get(k)]
        check(
            f"{name}: {len(ours)} merchant-months ({months[0]} to {months[-1]}), all 9 amounts",
            not diff,
            f"{len(diff)} lines differ, e.g. {sorted(diff)[:3]}" if diff else "0 differences",
        )
        totals = {f: sum(v[i] for v in ours.values()) for i, f in enumerate(FIELDS)}
        print(f"     residual ${totals['residual_cents'] / 100:,.2f}, "
              f"commission ${totals['commission_cents'] / 100:,.2f}")  # fmt: skip

    fact = dict(
        sql("SELECT date_format(txn_date, '%Y-%m'), count(*) FROM fact_transactions GROUP BY 1")
    )
    mv = dict(
        sql(
            "SELECT date_format(month_start, '%Y-%m'), sum(txn_count) "
            "FROM mv_merchant_month GROUP BY 1"
        )
    )
    check("no transaction dropped by the MV joins (count per month)", fact == mv,
          "" if fact == mv else f"fact={fact} mv={mv}")  # fmt: skip
    multi = sql(
        "SELECT count(*) FROM (SELECT month_start, merchant_id FROM mv_merchant_month "
        "GROUP BY 1, 2 HAVING count(DISTINCT agent_id) > 1) t"
    )[0][0]
    check("one agent per merchant-month (residual rounding level)", multi == "0", f"{multi} found")
    max_amount, max_net = sql(
        "SELECT (SELECT max(abs(amount_cents)) FROM fact_transactions), "
        "(SELECT max(abs(net_cents)) FROM mv_residual_commission)"
    )[0]
    check(
        "overflow bounds",
        int(max_amount) <= MAX_AMOUNT_CENTS and int(max_net) <= MAX_NET_CENTS,
        f"max |amount| {int(max_amount):,} <= {MAX_AMOUNT_CENTS:,}; "
        f"max |net| per merchant-month {int(max_net):,} <= {MAX_NET_CENTS:,}",
    )
    print("MONEY MATCHES TO THE CENT" if not failures else f"{len(failures)} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["full"]))
