"""Money rules (docs/money-rules.md), tested with the spec's hand-calculated examples."""

import re
from pathlib import Path

import numpy as np
import pytest

from generator import money
from generator.money import (
    CHARGEBACK,
    REFUND,
    SALE,
    commission,
    div_round,
    merchant_fee,
    processor_cost,
    residual,
)

# --- div_round: half away from zero, the same as StarRocks round() (checked live on 4.1.8) ---


@pytest.mark.parametrize(
    "n,d,expected",
    [
        (25, 10, 3),  # StarRocks round(2.5) = 3
        (-25, 10, -3),  # StarRocks round(-2.5) = -3
        (35, 10, 4),  # StarRocks round(3.5) = 4
        (125, 10, 13),  # StarRocks round(0.125, 2) = 0.13, in cents of a cent
        (24, 10, 2),
        (-24, 10, -2),
        (26, 10, 3),
        (0, 10, 0),
        (339350, 10000, 34),
        (265000, 10000, 27),  # E3: 26.5 -> 27, where Python round() gives 26
        (-1375000, 10000, -138),  # E5: -137.5 -> -138
    ],
)
def test_div_round(n, d, expected):
    assert div_round(n, d) == expected


def test_div_round_vectorized_matches_scalar():
    n = np.arange(-20000, 20001, 7, dtype=np.int64) * 125
    vec = div_round(n, 10000)
    assert vec.dtype == np.int64
    assert [int(x) for x in vec] == [div_round(int(x), 10000) for x in n]


def test_python_round_would_be_wrong():
    # The trap the helper avoids: Python rounds half to even.
    assert round(26.5) == 26
    assert div_round(265, 10) == 27


# --- Worked examples E1-E6 ---
P1, P2, P3 = 1, 2, 3
VISA, MC, AMEX = "visa", "mastercard", "amex"
ALPHA, BRAVO, CHARLIE = 1, 2, 3


@pytest.mark.parametrize(
    "name,txn_type,amount,brand,plan,processor,fee,cost",
    [
        ("E1 plain sale", SALE, 10000, VISA, P1, ALPHA, 285, 185),
        ("E2 normal rounding", SALE, 1234, MC, P1, BRAVO, 44, 32),
        ("E3 exact half", SALE, 1060, VISA, P2, ALPHA, 37, 29),
        ("E4 refund", REFUND, -10000, VISA, P1, ALPHA, -275, -175),
        ("E5 chargeback", CHARGEBACK, -5000, VISA, P1, ALPHA, 2362, 1912),
        ("E6 negative net", SALE, 2000, AMEX, P3, CHARLIE, 45, 58),
    ],
)
def test_worked_examples(name, txn_type, amount, brand, plan, processor, fee, cost):
    assert merchant_fee(amount, txn_type, plan) == fee, name
    assert processor_cost(amount, txn_type, brand, processor) == cost, name


def test_e8_residual_and_commission():
    nets = [
        merchant_fee(10000, SALE, P1) - processor_cost(10000, SALE, VISA, ALPHA),
        merchant_fee(-5000, CHARGEBACK, P1) - processor_cost(-5000, CHARGEBACK, VISA, ALPHA),
        merchant_fee(1060, SALE, P1) - processor_cost(1060, SALE, VISA, ALPHA),
    ]
    assert nets == [100, 450, 10]
    r = residual(sum(nets), ALPHA)
    assert r == 448
    assert commission(r, 4000) == 179


def test_amount_signs_are_enforced():
    with pytest.raises(ValueError):
        merchant_fee(-100, SALE, P1)
    with pytest.raises(ValueError):
        merchant_fee(100, REFUND, P1)


# --- Guard: no Python round() or // on money in the generator, outside the helper ---


def test_no_python_round_or_floor_division_in_generator():
    root = Path(money.__file__).parent
    offenders = []
    for path in root.glob("*.py"):
        if path.name == "money.py":
            continue
        for i, line in enumerate(path.read_text().splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"(?<![\w.])round\(|//", code):
                offenders.append(f"{path.name}:{i}: {line.strip()}")
    assert not offenders, "use money.div_round instead:\n" + "\n".join(offenders)
