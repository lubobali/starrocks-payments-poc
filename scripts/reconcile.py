"""Reconcile the money in StarRocks with its sources, to the cent (card 3.3). Exit 1 on any
unexplained difference.

    uv run python scripts/reconcile.py [--quick] [--no-refresh] [sets ...]   (default: full history)

(a) MVs fresh: refresh both money MVs WITH SYNC MODE, then check they are active, their last
    refresh did not fail, and every month's transaction count in the MV = the fact table.
    --no-refresh skips the refresh (to show that a stale MV is caught).
(b) Three engines agree, per month x processor x agent, for each batch data set:
    DuckDB on the raw Parquet (counts, sales, refunds, chargebacks), the generator's control totals
    (Python money rules: + fee, cost, net, residual, commission), and StarRocks (fact table and
    mv_residual_commission). Exact cents.
(c) Processor statements: pp_secure.sv_fin_reconciliation, read as finance_demo, must list exactly
    the mistakes in each set's answer key (_injected_statement_errors.json): same lines, status and
    cents, and nothing else.
(d) Live data: every message still in the Redpanda topic, parsed with the same rules as the
    Routine Load job, each txn_id once (replays overwrite in the Primary Key table), = the stream
    rows in StarRocks, row by row; bad messages = the job's rejected + reviewed counts; the stream
    month in the MV = the Python money rules on the topic's rows. Needs the stream idle.
(e) Row access: the sum of every agent's secure views = the company total (from card 3.2;
    --quick checks 10 agents and skips the total).
"""

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import duckdb
import pyarrow.compute as pc
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stream_check  # noqa: E402
import test_row_access as t  # noqa: E402  (login helpers and check())

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from generator import money  # noqa: E402
from generator.stream import STREAM_BASE, TOPIC, load_dims  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MVS = ["pennyperfect.mv_merchant_month", "pennyperfect.mv_residual_commission"]
RAW = ["txn_count", "sales_cents", "refunds_cents", "chargebacks_cents"]
MONEY = ["merchant_fee_cents", "processor_cost_cents", "net_cents", "residual_cents",
         "commission_cents"]  # fmt: skip
TYPE_SUMS = {"sales_cents": money.SALE, "refunds_cents": money.REFUND,
             "chargebacks_cents": money.CHARGEBACK}  # fmt: skip


def rows(user: str, query: str) -> list[list[str]]:
    out = t.val(user, query)
    return [line.split("\t") for line in out.splitlines()] if out else []


def num(v: str) -> int | None:
    return None if v == "NULL" else int(v)


def first_diffs(a: dict, b: dict, n: int = 3) -> str:
    keys = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    return f"{len(keys)} differ, e.g. " + "; ".join(
        f"{k}: {a.get(k)} vs {b.get(k)}" for k in keys[:n]
    )


# ---------- (a) MVs fresh ----------


def check_mvs(refresh: bool) -> None:
    if refresh:
        t0 = time.time()
        for mv in MVS:  # the lower MV first: the upper one reads it
            t.val("root", f"REFRESH MATERIALIZED VIEW {mv} WITH SYNC MODE")
        print(f"     both MVs refreshed (sync) in {time.time() - t0:.1f} s")
    for name, active, state, reason in rows(
        "root",
        "SELECT TABLE_NAME, IS_ACTIVE, LAST_REFRESH_STATE, "
        "coalesce(nullif(INACTIVE_REASON, ''), '-') "
        "FROM information_schema.materialized_views WHERE TABLE_SCHEMA = 'pennyperfect'",
    ):
        t.check(active == "true" and state in ("SUCCESS", "SKIPPED"),
                f"(a) {name} active, last refresh {state}",
                "" if active == "true" else reason)  # fmt: skip
    fact = dict(rows("root", "SELECT date_format(txn_date, '%Y-%m'), count(*) "
                             "FROM pennyperfect.fact_transactions GROUP BY 1"))  # fmt: skip
    mv = dict(rows("root", "SELECT date_format(month_start, '%Y-%m'), sum(txn_count) "
                           "FROM pennyperfect.mv_residual_commission GROUP BY 1"))  # fmt: skip
    t.check(fact == mv, f"(a) MV has every transaction of all {len(fact)} months (not stale)",
            "" if fact == mv else first_diffs(fact, mv))  # fmt: skip


# ---------- (b) three engines ----------


def duckdb_raw(data: Path) -> dict:
    con = duckdb.connect()
    q = f"""
        SELECT strftime(txn_date, '%Y-%m'), processor_id, agent_id, count(*),
               {", ".join(f"coalesce(sum(amount_cents) FILTER (WHERE txn_type = '{ty}'), 0)"
                          for ty in TYPE_SUMS.values())}
        FROM read_parquet('{data}/transactions/*.parquet')
        GROUP BY ALL"""  # fmt: skip
    return {(m, p, a): tuple(int(x) for x in vals) for m, p, a, *vals in con.sql(q).fetchall()}


def check_engines(name: str) -> None:
    data = ROOT / "data" / name
    t0 = time.time()
    duck = duckdb_raw(data)
    t_duck = time.time() - t0

    ct = pq.read_table(data / "control_totals.parquet")
    py: dict = defaultdict(lambda: [0] * 9)
    for r in ct.to_pylist():
        acc = py[(r["month"], r["processor_id"], r["agent_id"])]
        for i, f in enumerate(RAW + MONEY):
            acc[i] += r[f]
    py = {k: tuple(v) for k, v in py.items()}
    months = sorted(set(pc.unique(ct["month"]).to_pylist()))
    in_months = ",".join(f"'{m}-01'" for m in months)
    y, mo = map(int, months[-1].split("-"))
    after_last = f"{y + mo // 12}-{mo % 12 + 1:02d}-01"  # first day after the set's last month

    t0 = time.time()
    fact = {
        (m, int(p), int(a)): tuple(int(x) for x in vals)
        for m, p, a, *vals in rows("root", f"""
            SELECT date_format(txn_date, '%Y-%m'), processor_id, agent_id, count(*),
                   {", ".join(f"sum(if(txn_type = '{ty}', amount_cents, 0))"
                              for ty in TYPE_SUMS.values())}
            FROM pennyperfect.fact_transactions
            WHERE txn_date >= '{months[0]}-01' AND txn_date < '{after_last}'
              AND txn_id < {STREAM_BASE}
            GROUP BY 1, 2, 3""")
    }  # fmt: skip
    mv = {
        (m, int(p), int(a)): tuple(int(x) for x in vals)
        for m, p, a, *vals in rows("root", f"""
            SELECT date_format(month_start, '%Y-%m'), processor_id, agent_id,
                   {", ".join(f"sum({f})" for f in RAW + MONEY)}
            FROM pennyperfect.mv_residual_commission WHERE month_start IN ({in_months})
            GROUP BY 1, 2, 3""")
    }  # fmt: skip
    t_sr = time.time() - t0
    py_raw = {k: v[:4] for k, v in py.items()}
    label = f"(b) {name} ({months[0]} to {months[-1]}, {len(py)} month x processor x agent groups)"
    t.check(duck == py_raw, f"{label}: DuckDB on Parquet = Python control totals (4 raw amounts)",
            f"DuckDB {t_duck:.1f} s" if duck == py_raw else first_diffs(duck, py_raw))  # fmt: skip
    t.check(fact == duck, f"{label}: StarRocks fact table = DuckDB (4 raw amounts)",
            f"StarRocks {t_sr:.1f} s" if fact == duck else first_diffs(fact, duck))  # fmt: skip
    t.check(mv == py, f"{label}: StarRocks MV = Python money rules (9 amounts)",
            "" if mv == py else first_diffs(mv, py))  # fmt: skip
    tot = [sum(v[i] for v in py.values()) for i in range(9)]
    print(f"     {name}: {tot[0]:,} transactions, net ${tot[6] / 100:,.2f}, "
          f"residual ${tot[7] / 100:,.2f}, commission ${tot[8] / 100:,.2f}")  # fmt: skip


# ---------- (c) processor statements ----------


def check_statements(sets: list[str]) -> None:
    key = {}
    for name in sets:
        f = ROOT / "data" / name / "_injected_statement_errors.json"
        for e in json.loads(f.read_text()) if f.exists() else []:
            key[(e["month"], e["processor_id"], e["merchant_id"])] = (
                e["kind"], e["expected_cents"], e["paid_cents"], e["difference_cents"])  # fmt: skip
    found = {
        (m[:7], int(p), int(mid)): (st, num(exp), num(paid), int(diff))
        for m, p, mid, st, exp, paid, diff in rows("finance_demo", """
            SELECT month_start, processor_id, merchant_id, status, expected_cents, paid_cents,
                   difference_cents
            FROM pp_secure.sv_fin_reconciliation WHERE status <> 'MATCH'""")
    }  # fmt: skip
    by_kind = defaultdict(int)
    for v in found.values():
        by_kind[v[0]] += 1
    t.check(found == key,
            f"(c) statement view finds exactly the {len(key)} planted mistakes, 0 false alarms",
            ", ".join(f"{k} {n}" for k, n in sorted(by_kind.items()))
            if found == key else first_diffs(found, key))  # fmt: skip
    lines, matched = (int(x) for x in rows("finance_demo",
        "SELECT count(*), sum(status = 'MATCH') "
        "FROM pp_secure.sv_fin_reconciliation")[0])  # fmt: skip
    owed = -sum(v[3] for v in key.values() if v[0] in ("SHORT", "MISSING_LINE"))
    print(
        f"     {lines:,} statement lines, {matched:,} match; processors owe us ${owed / 100:,.2f}"
    )


# ---------- (d) live data ----------

AMOUNT = re.compile(r"^-?[0-9]{1,15}$")  # the job's money guard (sql/06_routine_load.sql)
NOT_NULL = [
    "txn_id", "txn_date", "txn_ts", "merchant_id", "processor_id", "agent_id", "txn_type",
    "currency", "amount_cents", "card_token", "card_last4", "card_brand", "card_bin",
]  # fmt: skip


def parse(raw: bytes) -> tuple[str, dict | None]:
    """('ok', row), ('rejected', None) like an error row of the job, or ('unparseable', None) like
    the cut-off JSON the job skips without counting."""
    try:
        m = json.loads(raw)
    except ValueError:
        return "unparseable", None
    if not isinstance(m, dict) or any(m.get(c) is None for c in NOT_NULL):
        return "rejected", None
    amount = m["amount_cents"]
    if isinstance(amount, bool) or not AMOUNT.match(str(amount)):
        return "rejected", None
    try:
        datetime.strptime(m["txn_ts"], "%Y-%m-%d %H:%M:%S")
        datetime.strptime(m["txn_date"], "%Y-%m-%d")
    except (TypeError, ValueError):
        return "rejected", None
    return "ok", {**m, "amount_cents": int(amount)}


def read_topic(hw: dict[str, int]) -> list[bytes]:
    from confluent_kafka import Consumer, TopicPartition

    c = Consumer({"bootstrap.servers": "127.0.0.1:19092", "group.id": f"recon-{time.time_ns()}",
                  "enable.auto.commit": False, "auto.offset.reset": "earliest"})  # fmt: skip
    c.assign([TopicPartition(TOPIC, int(p), lo) for p, (lo, _) in hw.items()])
    left = {int(p): hi - lo for p, (lo, hi) in hw.items()}
    out, t0 = [], time.time()
    while any(v > 0 for v in left.values()) and time.time() - t0 < 120:
        for msg in c.consume(num_messages=5000, timeout=1.0):
            if msg.error() is None and msg.offset() < hw[str(msg.partition())][1]:
                out.append(msg.value())
                left[msg.partition()] -= 1
    c.close()
    if any(v > 0 for v in left.values()):
        raise RuntimeError(f"could not read the whole topic: {left}")
    return out


def python_money(rows_: dict) -> dict:
    """Per (month, merchant): the 9 amounts by the Python money rules, for the topic's rows."""
    dims, _ = load_dims()
    first = int(dims.merchant_id[0])
    acc: dict = defaultdict(lambda: [0] * 7)
    for r in rows_.values():
        idx = r["merchant_id"] - first
        fee = money.merchant_fee(r["amount_cents"], r["txn_type"], int(dims.merchant_plan[idx]))
        cost = money.processor_cost(r["amount_cents"], r["txn_type"], r["card_brand"],
                                    r["processor_id"])  # fmt: skip
        a = acc[(r["txn_date"][:7], r["merchant_id"])]
        a[0] += 1
        for i, ty in enumerate(TYPE_SUMS.values(), start=1):
            a[i] += r["amount_cents"] if r["txn_type"] == ty else 0
        a[4], a[5], a[6] = a[4] + fee, a[5] + cost, a[6] + fee - cost
    out = {}
    for (m, mid), a in acc.items():
        idx = mid - first
        res = money.residual(a[6], int(dims.merchant_processor[idx]))
        com = money.commission(res, int(dims.agent_split_bps[dims.merchant_agent[idx]]))
        out[(m, mid)] = (*a, res, com)
    return out


def check_live() -> None:
    before = stream_check.check()
    hw = stream_check.topic_offsets(TOPIC)
    if before["lag"] != 0:
        t.check(False, "(d) live data: stream idle", f"lag {before['lag']}: run again when idle")
        return
    msgs = read_topic(hw)
    kinds, topic_rows = defaultdict(int), {}
    for raw in msgs:
        kind, r = parse(raw)
        kinds[kind] += 1
        if r:
            topic_rows[r["txn_id"]] = r  # replays: last one wins, like the Primary Key table
    replays = kinds["ok"] - len(topic_rows)
    starts = {p: lo for p, (lo, _) in hw.items()}
    full_topic = all(v == 0 for v in starts.values())
    cols = ["txn_id", "txn_date", "txn_ts", "merchant_id", "processor_id", "agent_id", "txn_type",
            "currency", "amount_cents", "card_brand", "card_last4"]  # fmt: skip
    sr = {
        int(r[0]): r
        for r in rows("root", f"SELECT {', '.join(cols)} FROM pennyperfect.fact_transactions "
                              f"WHERE txn_id >= {STREAM_BASE}")
    }  # fmt: skip
    topic_cmp = {k: [str(r[c]) for c in cols] for k, r in topic_rows.items()}
    if not full_topic:  # retention removed old messages: compare only the rows still in the topic
        sr = {k: v for k, v in sr.items() if k in topic_cmp}
    t.check(topic_cmp == sr,
            f"(d) live data: {len(topic_rows):,} stream rows in the topic = StarRocks, row by row",
            f"{len(msgs):,} messages, {replays} replays counted once"
            + ("" if full_topic else f"; topic starts at {starts} (7-day retention)")
            if topic_cmp == sr else first_diffs(topic_cmp, sr))  # fmt: skip
    gens = before["earlier_generations"]
    rejected = before["rejected"] + sum(g["rejected"] for g in gens)
    uncounted = before["uncounted"] + sum(g["uncounted"] for g in gens)
    t.check(kinds["rejected"] == rejected and kinds["unparseable"] == uncounted,
            "(d) live data: bad messages = the job's rejected + reviewed counts",
            f"rejected {kinds['rejected']} (job {rejected}), cut-off {kinds['unparseable']} "
            f"(job uncounted {uncounted})")  # fmt: skip
    stream_months = sorted({r["txn_date"][:7] for r in topic_rows.values()})
    ours = python_money(topic_rows)
    in_months = ",".join(f"'{m}-01'" for m in stream_months)
    mv = {
        (m, int(mid)): tuple(int(x) for x in vals)
        for m, mid, *vals in rows("root", f"""
            SELECT date_format(month_start, '%Y-%m'), merchant_id,
                   {", ".join(f"sum({f})" for f in RAW + MONEY)}
            FROM pennyperfect.mv_residual_commission WHERE month_start IN ({in_months})
            GROUP BY 1, 2""")
    }  # fmt: skip
    t.check(full_topic and mv == ours,
            f"(d) live data: MV for {', '.join(stream_months)} = Python money rules on the topic "
            f"({len(ours):,} merchants, 9 amounts)",
            "" if mv == ours else ("topic no longer complete" if not full_topic
                                   else first_diffs(mv, ours)))  # fmt: skip
    after = stream_check.topic_offsets(TOPIC)
    t.check(after == hw, "(d) live data: no new messages during the check")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("sets", nargs="*", default=["full", "history"])
    p.add_argument("--quick", action="store_true", help="10 agents for (e), no company total")
    p.add_argument("--no-refresh", action="store_true", help="skip the MV refresh in (a)")
    a = p.parse_args()
    t.load_passwords()
    t0 = time.time()
    print("== (a) materialized views fresh")
    check_mvs(refresh=not a.no_refresh)
    print("== (b) three engines agree")
    for name in a.sets:
        check_engines(name)
    print("== (c) processor statements")
    check_statements(a.sets)
    print("== (d) live data from the topic")
    check_live()
    print("== (e) row access adds up")
    t.test_every_agent(a.quick)
    failed = [label for ok, label in t.results if not ok]
    print(f"\n{len(t.results) - len(failed)} passed, {len(failed)} failed "
          f"({time.time() - t0:.0f} s)")  # fmt: skip
    print("RECONCILED TO THE CENT" if not failed else "NOT RECONCILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
