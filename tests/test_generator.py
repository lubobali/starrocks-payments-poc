"""Generator tests: repeatable, the right size and shape, safe card data, classified columns,
no floats for money, UTC timestamps, and totals that follow the money rules."""

import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
import yaml

from generator import money
from generator.cli import generate

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_no_card_numbers as pan_guard  # noqa: E402

SAMPLE = dict(merchants=10, agents=3, start=date(2026, 10, 1), days=61, per_merchant_day=20, seed=7)


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    path = tmp_path_factory.mktemp("sample")
    generate(out=path, **SAMPLE)
    return path


def read_all_txns(out):
    return pa.concat_tables(
        pq.read_table(f) for f in sorted((out / "transactions").glob("*.parquet"))
    )


def test_same_seed_same_bytes(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    small = dict(SAMPLE, days=5)
    generate(out=a, **small)
    generate(out=b, **small)
    files = sorted(p.relative_to(a) for p in a.rglob("*.parquet"))
    assert files
    for f in files:
        assert (
            hashlib.sha256((a / f).read_bytes()).digest()
            == hashlib.sha256((b / f).read_bytes()).digest()
        ), f


def test_sizes(out):
    assert pq.read_table(out / "dim_merchant.parquet").num_rows == 10
    assert pq.read_table(out / "dim_agent.parquet").num_rows == 3
    assert pq.read_table(out / "dim_processor.parquet").num_rows == 3
    assert len(list((out / "transactions").glob("*.parquet"))) == 61
    sales = pc.sum(pc.equal(read_all_txns(out)["txn_type"], "sale")).as_py()
    expected = 10 * 20 * 61
    assert 0.8 * expected < sales < 1.25 * expected


def test_every_agent_has_a_merchant(out):
    m = pq.read_table(out / "dim_merchant.parquet")
    assert set(m["agent_id"].to_pylist()) == set(
        pq.read_table(out / "dim_agent.parquet")["agent_id"].to_pylist()
    )


def test_refund_and_chargeback_rates(tmp_path):
    """Measured on sales from the first 30 days of a 90-day set, so every follow-up
    (refunds within 15 days, chargebacks within 61) has arrived."""
    generate(
        out=tmp_path,
        merchants=50,
        agents=5,
        start=date(2026, 7, 1),
        days=90,
        per_merchant_day=40,
        seed=3,
    )
    t = read_all_txns(tmp_path)
    early = pc.less(t["txn_date"], pa.scalar(date(2026, 7, 31), pa.date32()))
    sales = set(t.filter(pc.and_(early, pc.equal(t["txn_type"], "sale")))["txn_id"].to_pylist())
    origin = t["original_txn_id"].to_pylist()
    types = t["txn_type"].to_pylist()
    refunds = sum(1 for o, ty in zip(origin, types, strict=True) if ty == "refund" and o in sales)
    cbs = sum(1 for o, ty in zip(origin, types, strict=True) if ty == "chargeback" and o in sales)
    assert 0.017 < refunds / len(sales) < 0.023
    assert 0.002 < cbs / len(sales) < 0.004


def test_skew_a_few_big_merchants(tmp_path):
    generate(
        out=tmp_path,
        merchants=200,
        agents=10,
        start=date(2026, 10, 1),
        days=7,
        per_merchant_day=50,
        seed=5,
    )
    t = read_all_txns(tmp_path)
    counts = np.sort(np.bincount(t["merchant_id"].to_numpy() - 100001))[::-1]
    top10 = counts[: len(counts) // 10].sum() / counts.sum()
    assert top10 > 0.30  # top 10% of merchants carry well over 10% of transactions


def test_signs_and_follow_ups_point_to_sales(out):
    t = read_all_txns(out)
    types = t["txn_type"].to_pylist()
    amounts = t["amount_cents"].to_pylist()
    orig = t["original_txn_id"].to_pylist()
    sale_ids = {i for i, ty in zip(t["txn_id"].to_pylist(), types, strict=True) if ty == "sale"}
    for ty, a, o in zip(types, amounts, orig, strict=True):
        if ty == "sale":
            assert a > 0 and o is None
        else:
            assert a < 0 and o in sale_ids


def test_txn_ids_unique(out):
    ids = read_all_txns(out)["txn_id"]
    assert pc.count_distinct(ids).as_py() == len(ids)


def test_no_floats_for_money_and_utc_timestamps(out):
    for f in out.rglob("*.parquet"):
        schema = pq.read_schema(f)
        for field in schema:
            assert not pa.types.is_floating(field.type), f"{f.name}.{field.name}"
            assert not pa.types.is_decimal(field.type), f"{f.name}.{field.name}"
            if field.name.endswith("_cents"):
                assert field.type == pa.int64(), f"{f.name}.{field.name}"
            if pa.types.is_timestamp(field.type):
                assert field.type.tz is None  # written as UTC wall clock
    meta = pq.ParquetFile(next((out / "transactions").glob("*.parquet"))).schema
    ts = meta.column(meta.names.index("txn_ts")).logical_type
    assert ts.to_json() and json.loads(ts.to_json())["isAdjustedToUTC"] is False


def test_txn_date_matches_timestamp_in_utc(out):
    t = read_all_txns(out)
    assert pc.all(pc.equal(pc.cast(t["txn_ts"], pa.date32()), t["txn_date"])).as_py()
    for f in (out / "transactions").glob("*.parquet"):
        d = pq.read_table(f)["txn_date"].unique().to_pylist()
        assert len(d) == 1 and f.stem.endswith(d[0].isoformat())


def test_card_fields_are_safe(out):
    t = read_all_txns(out)
    assert all(len(x) == 4 and x.isdigit() for x in t["card_last4"].unique().to_pylist())
    assert all(len(x) == 6 and x.isdigit() for x in t["card_bin"].unique().to_pylist())
    assert all(x.startswith("tok_") for x in t["card_token"].unique().to_pylist())
    assert set(t["card_brand"].unique().to_pylist()) <= set(money.INTERCHANGE)
    for f in out.rglob("*.parquet"):
        text = str(pq.read_table(f).to_pylist())
        assert not pan_guard.find(text), f.name


def test_bank_accounts_are_fake_tokens(out):
    m = pq.read_table(out / "dim_merchant.parquet")
    assert all(x.startswith("bnk_") for x in m["bank_account_token"].to_pylist())


def test_every_output_column_is_classified(out):
    doc = yaml.safe_load((ROOT / "docs" / "data-classification.yaml").read_text())
    tables = doc["tables"]
    files = {"fact_transactions": next((out / "transactions").glob("*.parquet"))}
    for name in tables:
        f = out / f"{name}.parquet"
        if f.exists():
            files[name] = f
    files["processor_residuals"] = out / "processor_residuals.parquet"
    files["control_totals"] = out / "control_totals.parquet"
    for table, f in files.items():
        cols = set(pq.read_schema(f).names)
        planned = set(tables[table]["columns"])
        assert cols <= planned, f"{table}: not classified: {cols - planned}"


def test_control_totals_follow_money_rules(out):
    """Recompute every merchant-month from the raw rows with the scalar functions."""
    t = read_all_txns(out).to_pylist()
    merchants = {
        r["merchant_id"]: r for r in pq.read_table(out / "dim_merchant.parquet").to_pylist()
    }
    agents = {r["agent_id"]: r for r in pq.read_table(out / "dim_agent.parquet").to_pylist()}
    net, fee, cost = {}, {}, {}
    for r in t:
        m = merchants[r["merchant_id"]]
        key = (r["txn_date"].strftime("%Y-%m"), r["merchant_id"])
        f = money.merchant_fee(r["amount_cents"], r["txn_type"], m["pricing_plan_id"])
        c = money.processor_cost(
            r["amount_cents"], r["txn_type"], r["card_brand"], r["processor_id"]
        )
        fee[key] = fee.get(key, 0) + f
        cost[key] = cost.get(key, 0) + c
        net[key] = net.get(key, 0) + f - c
    ct = pq.read_table(out / "control_totals.parquet").to_pylist()
    assert {(r["month"], r["merchant_id"]) for r in ct} == set(net)
    for r in ct:
        key = (r["month"], r["merchant_id"])
        m = merchants[r["merchant_id"]]
        assert r["merchant_fee_cents"] == fee[key]
        assert r["processor_cost_cents"] == cost[key]
        assert r["net_cents"] == net[key]
        res = money.residual(net[key], m["processor_id"])
        assert r["residual_cents"] == res
        assert r["commission_cents"] == money.commission(
            res, agents[m["agent_id"]]["commission_split_bps"]
        )


def test_processor_statements_match_control_totals_by_default(out):
    st = {
        (r["statement_month"], r["merchant_id"]): r["residual_cents"]
        for r in pq.read_table(out / "processor_residuals.parquet").to_pylist()
    }
    ct = {
        (r["month"], r["merchant_id"]): r["residual_cents"]
        for r in pq.read_table(out / "control_totals.parquet").to_pylist()
    }
    assert st == ct


def test_injected_statement_errors(tmp_path):
    generate(out=tmp_path, statement_errors=3, **dict(SAMPLE, days=31))
    st = {
        (r["statement_month"], r["merchant_id"]): r["residual_cents"]
        for r in pq.read_table(tmp_path / "processor_residuals.parquet").to_pylist()
    }
    ct = {
        (r["month"], r["merchant_id"]): r["residual_cents"]
        for r in pq.read_table(tmp_path / "control_totals.parquet").to_pylist()
    }
    assert sum(st.get(k) != ct[k] for k in ct) == 3  # one short, one over, one missing line


def _statements(path):
    return {
        (r["statement_month"], r["processor_id"], r["merchant_id"]): r["residual_cents"]
        for r in pq.read_table(path / "processor_residuals.parquet").to_pylist()
    }


def test_rebuild_statements_all_kinds_and_answer_key(out, tmp_path):
    """Card 3.3: the answer key describes exactly how the statement differs from the truth."""
    import shutil

    from generator.cli import rebuild_statements
    from generator.statements import ERROR_KINDS

    for f in ("control_totals.parquet", "summary.json"):
        shutil.copy(out / f, tmp_path / f)
    key = rebuild_statements(tmp_path, statement_errors=8, seed=7)
    assert sorted(e["kind"] for e in key) == sorted(ERROR_KINDS * 2)  # 2 of each kind
    st = _statements(tmp_path)
    truth = {
        (r["month"], r["processor_id"], r["merchant_id"]): r["residual_cents"]
        for r in pq.read_table(tmp_path / "control_totals.parquet").to_pylist()
    }
    found = {}
    for k in truth.keys() | st.keys():
        exp, paid = truth.get(k), st.get(k)
        if exp != paid:
            found[k] = (exp, paid, (paid or 0) - (exp or 0))
    expected = {
        (e["month"], e["processor_id"], e["merchant_id"]): (
            e["expected_cents"], e["paid_cents"], e["difference_cents"])
        for e in key
    }  # fmt: skip
    assert found == expected
    for e in key:
        if e["kind"] in ("SHORT", "OVER"):
            assert 1 <= abs(e["difference_cents"]) <= 499
            assert (e["difference_cents"] < 0) == (e["kind"] == "SHORT")
    assert json.loads((tmp_path / "summary.json").read_text())["params"]["statement_errors"] == 8


def test_rebuild_statements_repeatable_and_zero_means_truth(out, tmp_path):
    import shutil

    from generator.cli import rebuild_statements

    shutil.copy(out / "control_totals.parquet", tmp_path / "control_totals.parquet")
    a = rebuild_statements(tmp_path, statement_errors=5, seed=7)
    b = rebuild_statements(tmp_path, statement_errors=5, seed=7)
    assert a == b
    rebuild_statements(tmp_path, statement_errors=0, seed=7)
    assert not (tmp_path / "_injected_statement_errors.json").exists()
    assert _statements(tmp_path) == _statements(out)


def test_summary_written(out):
    s = json.loads((out / "summary.json").read_text())
    assert s["params"]["seed"] == 7
    assert s["rows"]["transactions"] == read_all_txns(out).num_rows


def test_history_set_first_id_and_same_dimensions(tmp_path):
    """An older history set: ids start where we say, dimensions identical to the main set."""
    main, hist = tmp_path / "main", tmp_path / "hist"
    generate(out=main, **dict(SAMPLE, days=3))
    generate(
        out=hist,
        **dict(SAMPLE, start=date(2026, 6, 1), days=3),
        first_id=500_000,
        dims_start=SAMPLE["start"],
    )
    ids = read_all_txns(hist)["txn_id"]
    assert pc.min(ids).as_py() == 500_000
    for name in ["dim_merchant", "dim_agent", "dim_pricing_plan", "dim_processor"]:
        assert pq.read_table(main / f"{name}.parquet").equals(
            pq.read_table(hist / f"{name}.parquet")
        )
    assert pc.max(read_all_txns(hist)["txn_date"]).as_py() < SAMPLE["start"]
