"""PennyPerfect money rules: the Python build (source of truth). See docs/money-rules.md.

Integer cents and integer basis points only. Every rounding goes through div_round
(half away from zero), the same rule StarRocks round() uses. Python's round() and // are
never used on money anywhere else in the generator (a test checks).
"""

import numpy as np

SALE, REFUND, CHARGEBACK = "sale", "refund", "chargeback"
BPS = 10000

# Fictional rate tables (docs/money-rules.md). Not any real processor's or network's rates.
PLANS = {  # plan_id: (name, percent_bps, fixed_cents, chargeback_fee_cents)
    1: ("P1 Restaurant", 275, 10, 2500),
    2: ("P2 Retail", 250, 10, 2500),
    3: ("P3 High volume", 199, 5, 2500),
}
INTERCHANGE = {  # brand: (percent_bps, fixed_cents)
    "visa": (165, 10),
    "mastercard": (170, 10),
    "discover": (160, 5),
    "amex": (230, 10),
}
PROCESSORS = {  # processor_id: (name, markup_bps, share_bps, chargeback_cost_cents)
    1: ("Processor Alpha", 10, 8000, 2000),
    2: ("Processor Bravo", 12, 7500, 2000),
    3: ("Processor Charlie", 8, 8500, 2000),
}


def div_round(n, d):
    """n / d rounded half away from zero, in integer math. Works on ints and int64 arrays.

    d must be positive. Uses |n| so negative amounts round the same way as positive ones.
    """
    if isinstance(n, np.ndarray):
        n = n.astype(np.int64)
        return np.sign(n) * ((np.abs(n) * 2 + d) // (2 * d))
    q = (abs(n) * 2 + d) // (2 * d)
    return q if n >= 0 else -q


def _check_sign(amount: int, txn_type: str) -> None:
    if txn_type == SALE and amount <= 0:
        raise ValueError("a sale has a positive amount")
    if txn_type in (REFUND, CHARGEBACK) and amount >= 0:
        raise ValueError(f"a {txn_type} has a negative amount")


def merchant_fee(amount: int, txn_type: str, plan_id: int) -> int:
    _check_sign(amount, txn_type)
    _, pct, fixed, cb_fee = PLANS[plan_id]
    fee = div_round(amount * pct, BPS)
    if txn_type == SALE:
        return fee + fixed
    if txn_type == CHARGEBACK:
        return fee + cb_fee
    return fee  # refund: the fixed fee is not refunded


def processor_cost(amount: int, txn_type: str, brand: str, processor_id: int) -> int:
    _check_sign(amount, txn_type)
    ic_pct, ic_fixed = INTERCHANGE[brand]
    _, markup, _, cb_cost = PROCESSORS[processor_id]
    cost = div_round(amount * (ic_pct + markup), BPS)
    if txn_type == SALE:
        return cost + ic_fixed
    if txn_type == CHARGEBACK:
        return cost + cb_cost
    return cost  # refund: the fixed cost is not returned


def residual(net_sum: int, processor_id: int) -> int:
    """PennyPerfect's residual for one processor x merchant x month."""
    return div_round(net_sum * PROCESSORS[processor_id][2], BPS)


def commission(residual_cents: int, split_bps: int) -> int:
    """The agent's commission for one agent x merchant x processor x month."""
    return div_round(residual_cents * split_bps, BPS)
