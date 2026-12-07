"""Speed of agent questions through the secure views vs root on the base tables (card 3.2).

    uv run python scripts/time_secure_views.py [agent_user]    # default agent_0054 (busiest agent)

Each query: 1 warm-up run, then 10 runs; median and worst. The time is the mysql client's own
"(x sec)" inside the container, so docker start-up is not counted. Target: < 1 s.
"""

import os
import re
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_row_access as t  # noqa: E402

RUNS = 10


def timed(user: str, query: str) -> float:
    p = subprocess.run(
        [t.DOCKER, "exec", "-i", "-e", "MYSQL_PWD", t.CONTAINER, "mysql", "-h", "127.0.0.1",
         "-P", "9030", "-u", user, "-vvv"],
        input=query + ";\n", capture_output=True, text=True, check=True,
        env={**os.environ, "MYSQL_PWD": t.PW[user]},
    )  # fmt: skip
    m = re.search(r"\((\d+\.\d+) sec\)", p.stdout)
    if not m:
        raise RuntimeError(p.stdout[-300:])
    return float(m.group(1))


def bench(user: str, query: str) -> tuple[float, float]:
    timed(user, query)
    xs = [timed(user, query) for _ in range(RUNS)]
    return statistics.median(xs), max(xs)


def main() -> int:
    t.load_passwords()
    agent = sys.argv[1] if len(sys.argv) > 1 else "agent_0054"
    aid = t.val("root", f"SELECT agent_id FROM pennyperfect.dim_agent WHERE db_user = '{agent}'")
    nov = "'2026-11-01' AND '2026-11-30'"
    cases = [
        ("November commission by merchant",
         "SELECT merchant_id, sum(commission_cents) c FROM pp_secure.sv_my_earnings "
         "WHERE month_start = '2026-11-01' GROUP BY merchant_id ORDER BY c DESC LIMIT 10",
         "SELECT merchant_id, sum(commission_cents) c FROM pennyperfect.mv_residual_commission "
         f"WHERE agent_id = {aid} AND month_start = '2026-11-01' GROUP BY merchant_id "
         "ORDER BY c DESC LIMIT 10"),
        ("12 months of commission by month",
         "SELECT month_start, sum(commission_cents) FROM pp_secure.sv_my_earnings "
         "GROUP BY month_start ORDER BY month_start",
         "SELECT month_start, sum(commission_cents) FROM pennyperfect.mv_residual_commission "
         f"WHERE agent_id = {aid} GROUP BY month_start ORDER BY month_start"),
        ("November sales by merchant (raw transactions)",
         "SELECT merchant_id, count(*), sum(amount_cents) s FROM pp_secure.sv_my_transactions "
         f"WHERE txn_date BETWEEN {nov} GROUP BY merchant_id ORDER BY s DESC LIMIT 10",
         "SELECT merchant_id, count(*), sum(amount_cents) s FROM pennyperfect.fact_transactions "
         f"WHERE agent_id = {aid} AND txn_date BETWEEN {nov} GROUP BY merchant_id "
         "ORDER BY s DESC LIMIT 10"),
        ("One merchant's last 20 transactions",
         "SELECT txn_ts, txn_type, amount_cents, card_brand, card_last4 FROM "
         "pp_secure.sv_my_transactions WHERE merchant_id = (SELECT min(merchant_id) FROM "
         "pp_secure.sv_my_merchants) AND txn_date >= '2026-11-01' ORDER BY txn_ts DESC LIMIT 20",
         "SELECT txn_ts, txn_type, amount_cents, card_brand, card_last4 FROM "
         f"pennyperfect.fact_transactions WHERE agent_id = {aid} AND merchant_id = (SELECT "
         f"min(merchant_id) FROM pennyperfect.dim_merchant WHERE agent_id = {aid}) "
         "AND txn_date >= '2026-11-01' ORDER BY txn_ts DESC LIMIT 20"),
    ]  # fmt: skip
    # Card 7.2: the dashboard's "today so far" tile, on the 35-day view. On sv_my_transactions it
    # read all partitions (0.5-0.9 s alone, timeouts at 300 agents); its own, stricter target.
    today = ("Dashboard: today so far (recent view)",
             "SELECT count(*), sum(amount_cents) FROM pp_secure.sv_my_recent_transactions "
             "WHERE txn_date = CURRENT_DATE()",
             "SELECT count(*), sum(amount_cents) FROM pennyperfect.fact_transactions "
             f"WHERE agent_id = {aid} AND txn_date = CURRENT_DATE()")  # fmt: skip
    cases.append(today)
    print(f"{agent} (agent_id {aid}); {RUNS} runs each after 1 warm-up; seconds")
    print(f"{'question':48} {'view median':>11} {'worst':>6}   {'root median':>11} {'worst':>6}")
    worst, today_worst = 0.0, 0.0
    for label, view_q, base_q in cases:
        vm, vw = bench(agent, view_q)
        bm, bw = bench("root", base_q)
        worst = max(worst, vw)
        if label == today[0]:
            today_worst = vw
        print(f"{label:48} {vm:11.2f} {vw:6.2f}   {bm:11.2f} {bw:6.2f}")
    ok = worst < 1.0
    print(f"{'OK' if ok else 'FAIL'}: worst run through the views {worst:.2f} s (target < 1 s)")
    ok_today = today_worst < 0.3
    print(f"{'OK' if ok_today else 'FAIL'}: dashboard today tile worst {today_worst:.2f} s "
          "(target < 0.3 s, card 7.2)")  # fmt: skip
    return 0 if ok and ok_today else 1


if __name__ == "__main__":
    sys.exit(main())
