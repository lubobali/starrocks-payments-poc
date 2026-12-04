"""Card transactions for one day: sales, plus the refunds and chargebacks they cause later.

Vectorized with numpy. Timestamps are UTC. Amounts are integer cents; the only money math
here (partial refunds) goes through money.div_round.
"""

from dataclasses import dataclass
from datetime import date

import numpy as np

from generator import money
from generator.dims import RESTAURANT, CardPool, Dims

SALE_T, REFUND_T, CHARGEBACK_T = 0, 1, 2
TYPE_NAMES = np.array([money.SALE, money.REFUND, money.CHARGEBACK])

# Busier on Friday and the weekend, a little more at month-end (restaurants and retail).
WEEKDAY_FACTOR = [0.95, 0.95, 0.95, 1.0, 1.1, 1.2, 1.15]
REFUND_RATE, CHARGEBACK_RATE = 0.02, 0.003


@dataclass
class Rows:
    txn_id: np.ndarray
    ts: np.ndarray  # datetime64[s], UTC
    merchant: np.ndarray  # index into dims
    card: np.ndarray  # index into card pool
    ttype: np.ndarray  # SALE_T / REFUND_T / CHARGEBACK_T
    amount: np.ndarray  # int64 cents
    original: np.ndarray  # int64 txn_id of the sale, -1 for sales

    def __len__(self) -> int:
        return len(self.txn_id)

    def take(self, idx) -> "Rows":
        return Rows(*(getattr(self, f)[idx] for f in self.__dataclass_fields__))

    @staticmethod
    def concat(parts: list["Rows"]) -> "Rows":
        return Rows(
            *(np.concatenate([getattr(p, f) for p in parts]) for f in Rows.__dataclass_fields__)
        )


def day_factor(d: date) -> float:
    f = WEEKDAY_FACTOR[d.weekday()]
    next_month_start = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    if (next_month_start - d).days <= 2:
        f *= 1.1
    return f


def make_sales(
    d: date, dims: Dims, cards: CardPool, rng, per_merchant_day: float, first_id: int
) -> Rows:
    n_m = len(dims.merchant_id)
    n = int(rng.poisson(per_merchant_day * n_m * day_factor(d)))
    merchant = rng.choice(n_m, n, p=dims.merchant_weight)
    restaurant = dims.merchant_category[merchant] == RESTAURANT

    # Amount: log-normal around $28 at restaurants and $45 in retail, kept between $1 and $5,000.
    median = np.where(restaurant, 2800.0, 4500.0)
    sigma = np.where(restaurant, 0.6, 0.8)
    amount = np.clip(np.rint(median * np.exp(sigma * rng.standard_normal(n))), 100, 500000)

    # Time of day: restaurants peak at lunch and dinner, retail spreads over opening hours.
    lunch = rng.random(n) < 0.4
    hours = np.where(
        restaurant,
        np.where(lunch, rng.normal(12.5, 0.9, n), rng.normal(19.0, 1.3, n)),
        rng.uniform(9.0, 21.0, n),
    )
    seconds = np.clip((hours * 3600).astype(np.int64), 0, 86399)
    ts = np.datetime64(d, "s") + seconds.astype("timedelta64[s]")

    rows = Rows(
        txn_id=np.arange(first_id, first_id + n, dtype=np.int64),
        ts=ts,
        merchant=merchant,
        card=rng.integers(0, len(cards.token), n),
        ttype=np.full(n, SALE_T),
        amount=amount.astype(np.int64),
        original=np.full(n, -1, dtype=np.int64),
    )
    return rows.take(np.argsort(rows.ts, kind="stable"))


def make_follow_ups(sales: Rows, rng, first_id: int) -> Rows:
    """Refunds (~2%, 30% of them partial) within 14 days; chargebacks (~0.3%) in 20-60 days."""
    u = rng.random(len(sales))
    refund = u < REFUND_RATE
    chargeback = (u >= REFUND_RATE) & (u < REFUND_RATE + CHARGEBACK_RATE)
    pick = np.flatnonzero(refund | chargeback)
    is_cb = chargeback[pick]
    n = len(pick)

    delay = np.where(is_cb, rng.integers(20, 61, n), rng.integers(0, 15, n)) * 86400
    delay = delay + rng.integers(600, 86400, n)

    sale_amount = sales.amount[pick]
    partial = (~is_cb) & (rng.random(n) < 0.3)
    pct_bps = rng.integers(2000, 9001, n)
    amount = np.where(partial, money.div_round(sale_amount * pct_bps, money.BPS), sale_amount)

    return Rows(
        txn_id=np.arange(first_id, first_id + n, dtype=np.int64),
        ts=sales.ts[pick] + delay.astype("timedelta64[s]"),
        merchant=sales.merchant[pick],
        card=sales.card[pick],
        ttype=np.where(is_cb, CHARGEBACK_T, REFUND_T),
        amount=-amount.astype(np.int64),
        original=sales.txn_id[pick],
    )
