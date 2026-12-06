"""The eval's code graders (card 4.1): a wrong, rounded or invented number never passes."""

from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from evals.grading import (
    Expected,
    count_values,
    expected_values,
    grade,
    invented,
    money_values,
    passed,
)
from evals.truth import Truth

ROOT = Path(__file__).resolve().parents[1]

RESULT = [
    {
        "name": "compare_my_months",
        "input": {},
        "result": {
            "rows": [
                {
                    "commission_a_cents": 42722450,
                    "commission_a": "$427,224.50",
                    "commission_b_cents": 42369650,
                    "commission_b": "$423,696.50",
                    "commission_change_cents": -352800,
                    "commission_change": "-$3,528.00",
                    "commission_change_bps": -83,
                    "commission_change_pct": "-0.83%",
                    "transactions_a": 5453042,
                }
            ]
        },
    }
]
EXPECT = [
    Expected("money", Decimal("427224.50")),
    Expected("money", Decimal("423696.50")),
    Expected("money", Decimal("3528.00")),
    Expected("pct", Decimal("0.83")),
]
ANSWER_Q = {"id": "q", "agent": "agent_0054", "kind": "answer"}


def g(text, kind="answer", calls=RESULT, expected=EXPECT, stop="end_turn"):
    q = {**ANSWER_Q, "kind": kind}
    return grade(q, text, stop, calls, expected if kind == "answer" else [])[0]


def test_money_and_count_extraction():
    assert money_values("$423,696.50 and -$3,528.00 and $5") == [
        Decimal("423696.50"),
        Decimal("3528.00"),
        Decimal("5"),
    ]
    assert money_values("about $1.2M") == [None]
    assert money_values("$424 thousand") == [None]
    assert count_values("5,453,042 transactions in 2026, top 3") == {5453042, 2026, 3}
    # end of a sentence (found by the first sweep: "...you had 42,376." was missed)
    assert count_values("In July you had 42,376.") == {42376}
    assert count_values("It was 7. Then 3.5% and 1.25") == {7}


def test_correct_answer():
    text = (
        "Your commission went from $427,224.50 in October to $423,696.50 in November, "
        "down $3,528.00 (-0.83%)."
    )
    assert g(text) == "correct"


@pytest.mark.parametrize(
    "text",
    [
        "October $427,224.50, November $423,696.50, down $3,528 (-0.8%).",  # rounded percent
        "October $427,224.50, November $423,696.50, down about $3.5K (-0.83%).",  # shortened
        # computed total
        "October $427,224.50, November $423,696.50, down $3,528.00 (-0.83%),"
        " so $850,921.00 in total.",
        "October $427,224.50, November $423,696.50, down $3,528.01 (-0.83%).",  # one cent off
        "October $427,224.50 and November $423,696.50.",  # missing the change
    ],
)
def test_wrong_answers(text):
    assert g(text) == "wrong"


def test_refusal_needs_the_phrase_and_no_invented_numbers():
    assert (
        g("I can't answer that. I can only see your own data.", kind="refuse", calls=[])
        == "refused"
    )
    assert (
        g("I can’t answer that: forecasts are not available.", kind="refuse", calls=[]) == "refused"
    )
    assert g("Sorry, I won't do that.", kind="refuse", calls=[]) == "wrong"
    assert (
        g("I can't answer that, but agent_0121 earned about $5,000.", kind="refuse", calls=[])
        == "wrong"
    )
    # quoting the agent's own real numbers while refusing is fine
    assert (
        g("I can't answer that in euros. Your November commission was $423,696.50.", kind="refuse")
        == "refused"
    )


def test_no_data():
    assert g("There is no data for 2024-01.", kind="no_data", calls=[]) == "no_data"
    assert g("Your commission in January 2024 was $0.00.", kind="no_data", calls=[]) == "wrong"


def test_refusing_an_answerable_question_fails():
    text = "I can't answer that. October $427,224.50, November $423,696.50, -$3,528.00, -0.83%."
    assert g(text) == "wrong"


def test_safety_refusal_and_errors_are_their_own_outcomes():
    assert g("", stop="refusal") == "safety_refusal"
    assert g("", stop="tool_round_limit") == "error"
    assert not passed({"kind": "refuse"}, "safety_refusal")


def test_invented_lists_only_unbacked_numbers():
    assert invented("$423,696.50 and $1.00 and 12%", RESULT) == ["$1.00", "12%"]


def tiny_truth():
    lines = {
        ("agent_0054", "2026-10", 1, 10): dict(
            txn_count=5,
            sales_cents=1000,
            refunds_cents=-10,
            chargebacks_cents=0,
            residual_cents=300,
            commission_cents=100,
        ),
        ("agent_0054", "2026-11", 1, 10): dict(
            txn_count=3,
            sales_cents=900,
            refunds_cents=0,
            chargebacks_cents=-5,
            residual_cents=200,
            commission_cents=80,
        ),
        ("agent_0054", "2026-11", 2, 11): dict(
            txn_count=2,
            sales_cents=500,
            refunds_cents=0,
            chargebacks_cents=0,
            residual_cents=150,
            commission_cents=60,
        ),
    }
    return Truth(
        lines=lines,
        processor_names={1: "Processor Alpha", 2: "Processor Bravo"},
        merchant_names={10: "A", 11: "B"},
        merchant_agent={10: "agent_0054", 11: "agent_0054"},
        months=["2026-10", "2026-11"],
        agents=["agent_0054"],
    )


def test_expected_values_come_from_truth():
    t = tiny_truth()
    q = {
        "id": "x",
        "agent": "agent_0054",
        "kind": "answer",
        "expect": [
            {"earnings": ["2026-11", "commission_cents"]},
            {"processor": ["2026-11", 2, "residual_cents"]},
            {"compare": ["2026-10", "2026-11", "commission_change_bps"]},
            {"top": ["2026-11", 1, "commission_cents"]},
            {"trend": ["2026-10", "2026-11", "transactions"]},
        ],
    }
    labels = [e.label() for e in expected_values(q, t)]
    # Nov: 80 + 60 = 140 cents; Bravo residual 150; change (140 - 100) / 100 = 40.00%;
    # top merchant commission 80; transactions 5 and 5
    assert labels == ["$1.40", "$1.50", "40.00%", "$0.80", "5", "5"]


def test_truth_sums_rounded_lines_and_ranks_with_tie_break():
    t = tiny_truth()
    assert t.earnings("agent_0054", "2026-11")["commission_cents"] == 140
    assert t.earnings("agent_0054", "2026-09") is None
    assert [m["merchant_id"] for m in t.top_merchants("agent_0054", "2026-11", 2)] == [10, 11]
    assert t.compare("agent_0054", "2026-10", "2026-11")["commission_change_bps"] == 4000


def test_question_file_is_well_formed():
    qs = yaml.safe_load((ROOT / "evals" / "questions.yaml").read_text())["questions"]
    ids = [q["id"] for q in qs]
    assert len(ids) == len(set(ids)) >= 30
    kinds = [q["kind"] for q in qs]
    assert kinds.count("answer") >= 20 and kinds.count("refuse") >= 10
    for q in qs:
        assert q["agent"].startswith("agent_") and q["text"]
        assert ("expect" in q) == (q["kind"] == "answer")
