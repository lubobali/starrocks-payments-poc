"""Worked examples E1-E8 (docs/money-rules.md) through the real materialized views, to the cent.

Builds a small separate database (pp_money_test) with the same DDL as production, loads only the
example transactions, refreshes both MVs and compares every number with the document.

    uv run python scripts/test_money_sql.py
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from generator import money  # noqa: E402

DB = "pp_money_test"

# merchant_id: (plan, processor) ; every merchant has agent 1 (split 4000 bps, as in E8)
MERCHANTS = {1: (1, 1), 2: (1, 2), 3: (2, 1), 4: (1, 1), 5: (3, 3), 6: (1, 1)}
# (example, txn_id, merchant, timestamp, type, amount, brand)
TXNS = [
    ("E1", 1, 1, "2026-10-05 12:00:00", "sale", 10000, "visa"),
    ("E5", 2, 1, "2026-10-20 12:00:00", "chargeback", -5000, "visa"),
    ("E8", 3, 1, "2026-10-21 12:00:00", "sale", 1060, "visa"),
    ("E2", 4, 2, "2026-10-05 12:00:00", "sale", 1234, "mastercard"),
    ("E3", 5, 3, "2026-10-05 12:00:00", "sale", 1060, "visa"),
    ("E4", 6, 4, "2026-10-06 12:00:00", "refund", -10000, "visa"),
    ("E6", 7, 5, "2026-10-05 12:00:00", "sale", 2000, "amex"),
    ("E7", 8, 6, "2026-10-31 23:59:59", "sale", 10000, "visa"),
    ("E7", 9, 6, "2026-11-01 00:00:00", "refund", -10000, "visa"),
]
# Expected (month, merchant): (fee, cost, net, residual, commission), numbers from the document.
EXPECTED = {
    ("2026-10", 1): (285 + 2362 + 39, 185 + 1912 + 29, 560, 448, 179),  # E1 + E5 + sale = E8
    ("2026-10", 2): (44, 32, 12, None, None),  # E2
    ("2026-10", 3): (37, 29, 8, None, None),  # E3
    ("2026-10", 4): (-275, -175, -100, None, None),  # E4
    ("2026-10", 5): (45, 58, -13, None, None),  # E6
    ("2026-10", 6): (285, 185, 100, None, None),  # E7: the 23:59:59 sale stays in October
    ("2026-11", 6): (-275, -175, -100, None, None),  # E7: the 00:00:00 refund is November
}


def sql(text: str, db: str | None = DB) -> str:
    args = [str(ROOT / "scripts" / "sr_sql.sh"), "-N", "-B"] + (["-D", db] if db else [])
    r = subprocess.run(args, input=text, capture_output=True, text=True)  # noqa: S603
    if r.returncode:
        raise SystemExit(f"SQL failed: {r.stderr.strip()}")
    return r.stdout


def ddl(name: str) -> str:
    return re.sub(r"USE pennyperfect;", f"USE {DB};", (ROOT / "sql" / name).read_text())


def fee_by_month(merchant: int) -> dict[str, int]:
    out = sql(
        "SELECT date_format(month_start,'%Y-%m'), merchant_fee_cents FROM mv_residual_commission "
        f"WHERE merchant_id = {merchant}"
    )
    return {m: int(v) for m, v in (line.split("\t") for line in out.splitlines())}


def rate_change_test() -> int:
    """Plan P1 goes from 275 to 300 bps. A closed month (October) must not change by itself; the
    month that gets new data is recomputed whole; an explicit FORCE refresh re-prices October."""
    before = fee_by_month(6)
    sql("UPDATE dim_pricing_plan SET percent_bps = 300 WHERE pricing_plan_id = 1;")
    sql("INSERT INTO fact_transactions VALUES (10,'2026-11-02',6,'2026-11-02 10:00:00',1,1,"
        "'sale','USD',10000,NULL,'tok_test','0000','visa','400000');")  # fmt: skip
    sql("REFRESH MATERIALIZED VIEW mv_merchant_month WITH SYNC MODE;")
    sql("REFRESH MATERIALIZED VIEW mv_residual_commission WITH SYNC MODE;")
    after = fee_by_month(6)
    sql(
        "REFRESH MATERIALIZED VIEW mv_merchant_month PARTITION START ('2026-10-01') "
        "END ('2026-11-01') FORCE WITH SYNC MODE;"
    )
    sql("REFRESH MATERIALIZED VIEW mv_residual_commission FORCE WITH SYNC MODE;")
    forced = fee_by_month(6)
    checks = [
        ("closed October unchanged after a normal refresh", after["2026-10"] == before["2026-10"]),
        # November = old refund (-10000) + new sale (10000), both now priced at 300 bps
        ("November recomputed whole at the new rate", after["2026-11"] == -300 + 300 + 10),
        ("October re-priced only by the explicit FORCE refresh", forced["2026-10"] == 300 + 10),
    ]
    for label, ok in checks:
        oct_ = f"Oct {before['2026-10']} -> {after['2026-10']} -> {forced['2026-10']}"
        nov = f"Nov {before['2026-11']} -> {after['2026-11']}"
        print(f"{'ok  ' if ok else 'FAIL'} rate change: {label}  ({oct_}, {nov})")
    return sum(not ok for _, ok in checks)


def main() -> int:
    sql(f"DROP DATABASE IF EXISTS {DB} FORCE; CREATE DATABASE {DB};", db=None)
    sql(ddl("02_dimensions.sql") + ddl("04_fact_transactions.sql"))
    rows = [
        *(f"INSERT INTO dim_pricing_plan VALUES ({i},'{n}',{p},{f},{c},'2025-01-01');"
          for i, (n, p, f, c) in money.PLANS.items()),
        *(f"INSERT INTO dim_interchange VALUES ('{b}',{p},{f});"
          for b, (p, f) in money.INTERCHANGE.items()),
        *(f"INSERT INTO dim_processor VALUES ({i},'{n}',{m},{s},{c});"
          for i, (n, m, s, c) in money.PROCESSORS.items()),
        "INSERT INTO dim_agent VALUES "
        "(1,'Test Agent','a@agents.pennyperfect.example','agent_1',4000,'active');",
        *(f"INSERT INTO dim_merchant VALUES ({m},'Test {m}','5812','Austin','TX',1,{proc},{plan},"
          f"'2025-01-01','active','bnk_test','0000');" for m, (plan, proc) in MERCHANTS.items()),
        *(f"INSERT INTO fact_transactions VALUES ({i},'{ts[:10]}',{m},'{ts}',{MERCHANTS[m][1]},1,"
          f"'{t}','USD',{a},NULL,'tok_test','0000','{b}','400000');"
          for _, i, m, ts, t, a, b in TXNS),
    ]  # fmt: skip
    sql("\n".join(rows))
    sql(ddl("07_money_mvs.sql"))
    sql("REFRESH MATERIALIZED VIEW mv_merchant_month WITH SYNC MODE;")
    sql("REFRESH MATERIALIZED VIEW mv_residual_commission WITH SYNC MODE;")
    out = sql(
        "SELECT date_format(month_start,'%Y-%m'), merchant_id, merchant_fee_cents, "
        "processor_cost_cents, net_cents, residual_cents, commission_cents, processor_id "
        "FROM mv_residual_commission ORDER BY 1, 2"
    )
    got = {}
    for line in out.splitlines():
        m, mid, *vals, proc = line.split("\t")
        got[(m, int(mid))] = tuple(int(v) for v in vals), int(proc)
    bad = 0
    for key, (fee, cost, net, res, com) in EXPECTED.items():
        if key not in got:
            print(f"FAIL {key}: missing")
            bad += 1
            continue
        vals, proc = got[key]
        res = res if res is not None else money.residual(net, proc)
        com = com if com is not None else money.commission(res, 4000)
        want = (fee, cost, net, res, com)
        ok = vals == want
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {key}: fee,cost,net,residual,commission = {vals}"
              + ("" if ok else f"  expected {want}"))  # fmt: skip
    if set(got) != set(EXPECTED):
        print(f"FAIL unexpected rows: {set(got) - set(EXPECTED)}")
        bad += 1
    bad += rate_change_test()
    sql(f"DROP DATABASE {DB} FORCE;", db=None)
    print("E1-E8 MATCH TO THE CENT, RATE CHANGE SAFE" if not bad else f"{bad} FAILED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
