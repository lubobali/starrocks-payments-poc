"""Generate a PennyPerfect data set: dimensions, daily transaction files, processor statements
and control totals.

    uv run python -m generator.cli --merchants 10 --agents 3 --days 61 --out data/sample
    uv run python -m generator.cli --merchants 5000 --agents 300 --days 1 --out data/full
    uv run python -m generator.cli --statements-only --statement-errors 12 --out data/full

--statements-only rebuilds only processor_residuals.parquet (and the answer key) from the set's
control totals, so the transactions stay byte for byte the same (card 3.3).
"""

import argparse
import json
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from generator.dims import make_card_pool, make_dims
from generator.statements import MonthTotals, fees, processor_statements
from generator.transactions import TYPE_NAMES, Rows, make_follow_ups, make_sales

VERSION = "0.1.0"


def _write(table: pa.Table, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd")


def _txn_table(rows: Rows, d: date, dims, cards) -> pa.Table:
    n = len(rows)
    original = pa.array(rows.original, mask=rows.original < 0)
    return pa.table(
        {
            "txn_id": pa.array(rows.txn_id),
            # UTC wall clock without a time zone: Parquet isAdjustedToUTC=false, so StarRocks
            # loads it as written, whatever the session time zone is.
            "txn_ts": pa.array(rows.ts.astype("datetime64[us]"), pa.timestamp("us")),
            "txn_date": pa.array([d] * n, pa.date32()),
            "merchant_id": pa.array(dims.merchant_id[rows.merchant]),
            "processor_id": pa.array(dims.merchant_processor[rows.merchant]),
            "agent_id": pa.array(dims.agent_id[dims.merchant_agent[rows.merchant]]),
            "txn_type": pa.array(TYPE_NAMES[rows.ttype].tolist()),
            "currency": pa.array(["USD"] * n),
            "amount_cents": pa.array(rows.amount, pa.int64()),
            "original_txn_id": original,
            "card_token": cards.token.take(pa.array(rows.card)),
            "card_last4": cards.last4.take(pa.array(rows.card)),
            "card_brand": cards.brand.take(pa.array(rows.card)),
            "card_bin": cards.bin.take(pa.array(rows.card)),
        }
    )


def generate(
    out,
    merchants: int,
    agents: int,
    start: date,
    days: int,
    per_merchant_day: float = 400.0,
    seed: int = 42,
    statement_errors: int = 0,
    first_id: int = 1,
    dims_start: date | None = None,
) -> dict:
    """Write the data set to `out` and return its summary. Same arguments -> same files.

    first_id: first txn_id, so a second set (older history) never reuses ids of the first.
    dims_start: the date the dimensions are built for (default: start). Give two sets the same
    dims_start and seed and they get identical merchants, agents and card pool.
    """
    t0 = time.perf_counter()
    out = Path(out)
    rng = np.random.default_rng(seed)
    dims = make_dims(merchants, agents, dims_start or start, rng)
    cards = make_card_pool(max(1000, merchants * 40), rng)
    for name, table in dims.tables.items():
        _write(table, out / f"{name}.parquet")

    end = start + timedelta(days=days - 1)
    pending: dict[date, list[Rows]] = {}
    totals = MonthTotals(merchants)
    next_id, n_rows, dropped = first_id, 0, 0

    for i in range(days):
        d = start + timedelta(days=i)
        sales = make_sales(d, dims, cards, rng, per_merchant_day, next_id)
        next_id += len(sales)
        follow = make_follow_ups(sales, rng, next_id)
        next_id += len(follow)
        follow_day = follow.ts.astype("datetime64[D]")
        for day in np.unique(follow_day):
            fd = day.astype(date)
            part = follow.take(follow_day == day)
            if fd > end:
                dropped += len(part)  # would happen after the data set ends
            else:
                pending.setdefault(fd, []).append(part)

        rows = Rows.concat([sales, *pending.pop(d, [])])
        rows = rows.take(np.lexsort((rows.txn_id, rows.ts)))
        fee, cost = fees(rows, dims, cards)
        totals.add(d.strftime("%Y-%m"), rows, fee, cost)
        _write(
            _txn_table(rows, d, dims, cards), out / "transactions" / f"txn_{d.isoformat()}.parquet"
        )
        n_rows += len(rows)

    control = totals.control_totals(dims)
    statements, injected = processor_statements(control, statement_errors, rng)
    _write(control, out / "control_totals.parquet")
    _write(statements, out / "processor_residuals.parquet")
    if injected:  # the answer key for reconciliation (3.3); not data PennyPerfect would have
        (out / "_injected_statement_errors.json").write_text(json.dumps(injected, indent=2))

    by_month = {}
    for r in (
        control.group_by("month")
        .aggregate(
            [
                (c, "sum")
                for c in [
                    "txn_count",
                    "merchant_fee_cents",
                    "processor_cost_cents",
                    "net_cents",
                    "residual_cents",
                    "commission_cents",
                ]
            ]
        )
        .sort_by("month")
        .to_pylist()
    ):
        by_month[r.pop("month")] = {k.removesuffix("_sum"): v for k, v in r.items()}

    elapsed = time.perf_counter() - t0
    summary = {
        "generator_version": VERSION,
        "params": {
            "merchants": merchants,
            "agents": agents,
            "start": start.isoformat(),
            "days": days,
            "per_merchant_day": per_merchant_day,
            "seed": seed,
            "statement_errors": statement_errors,
            "first_id": first_id,
            "dims_start": (dims_start or start).isoformat(),
        },
        "rows": {
            "transactions": n_rows,
            "follow_ups_dropped_after_end": dropped,
            "control_totals": control.num_rows,
        },
        "totals_by_month": by_month,
        "seconds": float(f"{elapsed:.2f}"),
        "rows_per_second": int(n_rows / elapsed) if elapsed else None,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


STATEMENTS_SEED_SALT = 33  # statements-only: its own random stream, not the one the data used


def rebuild_statements(out: Path, statement_errors: int, seed: int = 42) -> list:
    """Rewrite processor_residuals.parquet of an existing set with `statement_errors` mistakes.
    Same arguments -> same file. Writes or removes the answer key; records it in summary.json."""
    out = Path(out)
    control = pq.read_table(out / "control_totals.parquet")
    rng = np.random.default_rng([seed, STATEMENTS_SEED_SALT])
    statements, injected = processor_statements(control, statement_errors, rng)
    _write(statements, out / "processor_residuals.parquet")
    key = out / "_injected_statement_errors.json"
    if injected:
        key.write_text(json.dumps(injected, indent=2))
    else:
        key.unlink(missing_ok=True)
    summary_path = out / "summary.json"
    if summary_path.exists():
        summary = json.loads(summary_path.read_text())
        summary["params"]["statement_errors"] = statement_errors
        summary["params"]["statements_rebuilt_with_seed"] = [seed, STATEMENTS_SEED_SALT]
        summary_path.write_text(json.dumps(summary, indent=2))
    return injected


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--merchants", type=int, default=5000)
    p.add_argument("--agents", type=int, default=300)
    p.add_argument("--start", type=date.fromisoformat, default=date(2026, 10, 1))
    p.add_argument("--days", type=int, default=1)
    p.add_argument(
        "--per-merchant-day",
        type=float,
        default=400.0,
        help="average sales per merchant per day (400 x 5000 = ~2M a day)",
    )
    p.add_argument("--seed", type=int, default=42)
    p.add_argument(
        "--statement-errors",
        type=int,
        default=0,
        help="inject this many statement mistakes (short, over, missing, unknown, in turn)",
    )
    p.add_argument(
        "--statements-only",
        action="store_true",
        help="only rebuild processor_residuals.parquet of the existing set in --out",
    )
    p.add_argument("--first-id", type=int, default=1, help="first txn_id (history sets)")
    p.add_argument(
        "--dims-start",
        type=date.fromisoformat,
        default=None,
        help="build dimensions for this date (default --start); same value = same merchants",
    )
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.statements_only:
        injected = rebuild_statements(a.out, a.statement_errors, a.seed)
        kinds = sorted({e["kind"] for e in injected})
        print(json.dumps({"statements": str(a.out), "mistakes": len(injected), "kinds": kinds}))
        return
    s = generate(
        a.out,
        a.merchants,
        a.agents,
        a.start,
        a.days,
        a.per_merchant_day,
        a.seed,
        a.statement_errors,
        a.first_id,
        a.dims_start,
    )
    print(json.dumps({k: s[k] for k in ("params", "rows", "seconds", "rows_per_second")}, indent=2))


if __name__ == "__main__":
    main()
