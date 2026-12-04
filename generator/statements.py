"""Fees per transaction, monthly residuals and commissions, processor statements, control totals.

Vectorized versions of the money rules in money.py (tests check they give the same cents).
"""

import numpy as np
import pyarrow as pa

from generator import money
from generator.dims import BRANDS, CardPool, Dims
from generator.transactions import CHARGEBACK_T, REFUND_T, SALE_T, Rows


def _by_id(table: dict, pos: int) -> np.ndarray:
    out = np.zeros(max(table) + 1, dtype=np.int64)
    for key, values in table.items():
        out[key] = values[pos]
    return out


PLAN_PCT, PLAN_FIXED, PLAN_CB_FEE = (_by_id(money.PLANS, i) for i in (1, 2, 3))
PROC_MARKUP, PROC_SHARE, PROC_CB_COST = (_by_id(money.PROCESSORS, i) for i in (1, 2, 3))
IC_PCT = np.array([money.INTERCHANGE[b][0] for b in BRANDS], dtype=np.int64)
IC_FIXED = np.array([money.INTERCHANGE[b][1] for b in BRANDS], dtype=np.int64)

FIELDS = [
    "txn_count",
    "sales_cents",
    "refunds_cents",
    "chargebacks_cents",
    "merchant_fee_cents",
    "processor_cost_cents",
    "net_cents",
]


def fees(rows: Rows, dims: Dims, cards: CardPool) -> tuple[np.ndarray, np.ndarray]:
    """Merchant fee and processor cost for every row, in cents (docs/money-rules.md)."""
    plan = dims.merchant_plan[rows.merchant]
    proc = dims.merchant_processor[rows.merchant]
    brand = cards.brand_idx[rows.card]
    sale, cb = rows.ttype == SALE_T, rows.ttype == CHARGEBACK_T

    fee = money.div_round(rows.amount * PLAN_PCT[plan], money.BPS)
    fee = fee + np.where(sale, PLAN_FIXED[plan], np.where(cb, PLAN_CB_FEE[plan], 0))

    cost = money.div_round(rows.amount * (IC_PCT[brand] + PROC_MARKUP[proc]), money.BPS)
    cost = cost + np.where(sale, IC_FIXED[brand], np.where(cb, PROC_CB_COST[proc], 0))
    return fee, cost


class MonthTotals:
    """Running per-merchant sums for each UTC month."""

    def __init__(self, n_merchants: int):
        self.n = n_merchants
        self.months: dict[str, dict[str, np.ndarray]] = {}

    def add(self, month: str, rows: Rows, fee: np.ndarray, cost: np.ndarray) -> None:
        acc = self.months.setdefault(month, {f: np.zeros(self.n, dtype=np.int64) for f in FIELDS})
        m = rows.merchant
        np.add.at(acc["txn_count"], m, 1)
        np.add.at(acc["sales_cents"], m, np.where(rows.ttype == SALE_T, rows.amount, 0))
        np.add.at(acc["refunds_cents"], m, np.where(rows.ttype == REFUND_T, rows.amount, 0))
        np.add.at(acc["chargebacks_cents"], m, np.where(rows.ttype == CHARGEBACK_T, rows.amount, 0))
        np.add.at(acc["merchant_fee_cents"], m, fee)
        np.add.at(acc["processor_cost_cents"], m, cost)
        np.add.at(acc["net_cents"], m, fee - cost)

    def control_totals(self, dims: Dims) -> pa.Table:
        """One row per month x merchant with activity: residual and commission per the rules."""
        parts = []
        for month in sorted(self.months):
            acc = self.months[month]
            active = np.flatnonzero(acc["txn_count"])
            proc = dims.merchant_processor[active]
            agent = dims.merchant_agent[active]
            residual = money.div_round(acc["net_cents"][active] * PROC_SHARE[proc], money.BPS)
            commission = money.div_round(residual * dims.agent_split_bps[agent], money.BPS)
            cols = {
                "month": pa.array([month] * len(active)),
                "processor_id": pa.array(proc, pa.int64()),
                "merchant_id": pa.array(dims.merchant_id[active]),
                "agent_id": pa.array(dims.agent_id[agent]),
            }
            cols.update({f: pa.array(acc[f][active], pa.int64()) for f in FIELDS})
            cols["residual_cents"] = pa.array(residual, pa.int64())
            cols["commission_cents"] = pa.array(commission, pa.int64())
            parts.append(pa.table(cols))
        return pa.concat_tables(parts)


def processor_statements(control: pa.Table, errors: int, rng) -> tuple[pa.Table, list]:
    """What each processor reports it paid PennyPerfect. Equal to the truth unless `errors`
    short payments are injected on purpose (for the reconciliation story in card 3.3)."""
    residual = control["residual_cents"].to_numpy().copy()
    injected = []
    if errors:
        pick = rng.choice(len(residual), size=min(errors, len(residual)), replace=False)
        short = rng.integers(1, 500, len(pick))
        residual[pick] -= short
        for i, s in zip(pick, short, strict=True):
            injected.append(
                {
                    "month": control["month"][int(i)].as_py(),
                    "merchant_id": control["merchant_id"][int(i)].as_py(),
                    "short_cents": int(s),
                }
            )
    table = pa.table(
        {
            "statement_month": control["month"],
            "processor_id": control["processor_id"],
            "merchant_id": control["merchant_id"],
            "residual_cents": pa.array(residual, pa.int64()),
        }
    )
    return table, injected
