"""Live producer tests: message shape, UTC string time, id range, joins, card rules."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from generator import money
from generator.cli import generate
from generator.stream import STREAM_BASE, Producer, bad_messages, first_id_for, load_dims

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_no_card_numbers as pan_guard  # noqa: E402

NOW = datetime(2026, 10, 31, 23, 59, 59, tzinfo=UTC)
FIELDS = {
    "txn_id", "txn_date", "txn_ts", "merchant_id", "processor_id", "agent_id", "txn_type",
    "currency", "amount_cents", "original_txn_id", "card_token", "card_last4", "card_brand",
    "card_bin",
}  # fmt: skip


@pytest.fixture(scope="module")
def msgs():
    dims, cards = load_dims(merchants=20, agents=4, seed=7)
    p = Producer(dims, cards, np.random.default_rng(1), first_id_for(NOW))
    return [p.message(NOW) for _ in range(3000)]


def test_fields_match_the_table(msgs):
    assert all(set(m) == FIELDS for m in msgs)


def test_time_is_a_utc_string(msgs):
    assert msgs[0]["txn_ts"] == "2026-10-31 23:59:59"
    assert msgs[0]["txn_date"] == "2026-10-31"


def test_ids_never_collide_with_batch_ids(msgs):
    ids = [m["txn_id"] for m in msgs]
    assert min(ids) > STREAM_BASE and len(set(ids)) == len(ids)
    assert first_id_for(datetime(2030, 1, 1, tzinfo=UTC)) < 2**63 - 1


def test_refunds_point_at_earlier_streamed_sales(msgs):
    sales = {}
    refunds = 0
    for m in msgs:
        if m["txn_type"] == money.SALE:
            assert m["amount_cents"] > 0 and m["original_txn_id"] is None
            sales[m["txn_id"]] = m
        else:
            refunds += 1
            s = sales[m["original_txn_id"]]
            assert m["txn_type"] == money.REFUND
            assert -s["amount_cents"] <= m["amount_cents"] < 0
            assert m["merchant_id"] == s["merchant_id"] and m["card_token"] == s["card_token"]
    assert 0.01 < refunds / len(msgs) < 0.03


def test_rows_join_the_batch_dimensions(msgs, tmp_path):
    """Same seed -> the same merchants, agents and processors as generator.cli."""
    generate(out=tmp_path, merchants=20, agents=4, start=NOW.date(), days=1, seed=7)
    merchants = {
        r["merchant_id"]: r for r in pq.read_table(tmp_path / "dim_merchant.parquet").to_pylist()
    }
    for m in msgs:
        r = merchants[m["merchant_id"]]
        assert (m["agent_id"], m["processor_id"]) == (r["agent_id"], r["processor_id"])


def test_card_rules(msgs):
    for m in msgs:
        assert m["card_token"].startswith("tok_")
        assert len(m["card_last4"]) == 4 and len(m["card_bin"]) == 6
        assert m["card_brand"] in money.INTERCHANGE
    assert not pan_guard.find(json.dumps(msgs))


def test_bad_messages_are_really_bad(msgs):
    bad = bad_messages(8, msgs[0])
    assert len(bad) == 8
    for b in bad:
        try:
            m = json.loads(b)
        except json.JSONDecodeError:
            continue  # cut off halfway
        assert (
            "txn_id" not in m
            or isinstance(m["amount_cents"], str)
            or m["txn_ts"] != msgs[0]["txn_ts"]
        )
