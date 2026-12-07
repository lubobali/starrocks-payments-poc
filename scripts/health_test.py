#!/usr/bin/env python3
"""The health check sees real trouble and stays quiet on a healthy cluster (card 7.1).

    make health-test        (needs make up, make security, make ai-log-start; no API cost)

Each case breaks one thing on the live cluster, runs the check, and puts it back in a finally
block, so a failed run leaves nothing broken:
  * a Routine Load job paused (the AI answers stream, the least used)  -> H1 fails
  * an extra role granted to a test agent                              -> S1 fails
  * the clock moved 30 minutes ahead with no new audit row             -> Q1 fails (like R8)
Then pp_health's privileges (no data table, view or MV row) and the canary guard.
"""

import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from health import checks as c  # noqa: E402
from health.__main__ import HEALTH_USER, canaries, canary_hits, collect, render, utcnow  # noqa: E402
from watcher.db import connect  # noqa: E402

SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")
JOB = "pp_ai.pp_ai_answers_stream"
TEST_AGENT = "agent_0091"  # in no other test's way (the watcher tests use 0092-0097)
FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


def admin(sql: str) -> None:
    """Root, through sr_sql.sh (it reads the password; nothing on a command line)."""
    subprocess.run([SR_SQL, "-e", sql], check=True, capture_output=True)  # noqa: S603 (our script)


def status(results: list[c.Result], cid: str) -> c.Result:
    return next(r for r in results if r.id == cid)


def main() -> int:
    print("-- a healthy cluster --")
    results, _ = collect(utcnow())
    bad = [f"{r.id} {r.status}" for r in results if r.status in ("fail", "unknown")]
    check(not bad, "no check fails or is unknown on the healthy cluster", str(bad))
    for r in results:
        print(f"     {r.id:3} {r.status:7} {r.value[:90]}")

    print("\n-- break one thing at a time, then put it back --")
    try:
        admin(f"PAUSE ROUTINE LOAD FOR {JOB}")
        h1 = status(collect(utcnow())[0], "H1")
        check(
            h1.status == "fail" and any("PAUSED" in x for x in h1.lines),
            "H1 fails: a paused job",
            h1.value,
        )
    finally:
        admin(f"RESUME ROUTINE LOAD FOR {JOB}")
    # After RESUME a job passes through NEED_SCHEDULE for a few seconds (H1 warns then).
    h1 = None
    for _ in range(12):
        h1 = status(collect(utcnow())[0], "H1")
        if h1.status == "ok":
            break
        time.sleep(5)
    check(h1.status == "ok", "H1 ok again after RESUME", h1.value)

    try:
        admin(f"GRANT pp_finance TO USER {TEST_AGENT}")
        s1 = status(collect(utcnow())[0], "S1")
        check(s1.status == "fail" and any("agents hold other roles" in x for x in s1.lines),
              "S1 fails: an agent got pp_finance", str(s1.lines[:2]))  # fmt: skip
    finally:
        admin(f"REVOKE pp_finance FROM USER {TEST_AGENT}")
    check(status(collect(utcnow())[0], "S1").status == "ok", "S1 ok again after REVOKE")

    later = utcnow() + timedelta(minutes=30)  # as if nothing had been logged for 30 minutes
    q1 = status(collect(later)[0], "Q1")
    check(q1.status == "fail", "Q1 fails: no audit row for 30 minutes", q1.value)

    print("\n-- pp_health reads no data table, view or MV row (it reads metadata and logs) --")
    conn = connect(HEALTH_USER)
    for label, sql in [
        ("reads no transaction", "SELECT count(*) FROM pennyperfect.fact_transactions"),
        ("reads no MV row", "SELECT count(*) FROM pennyperfect.mv_merchant_month"),
        ("reads no other MV row", "SELECT count(*) FROM pennyperfect.mv_residual_commission"),
        ("reads no secure view", "SELECT count(*) FROM pp_secure.sv_my_earnings"),
        ("reads no finance view", "SELECT count(*) FROM pp_secure.sv_fin_earnings"),
        ("has no OPERATE (fe_metrics)", "SELECT count(*) FROM information_schema.fe_metrics"),
        (
            "writes no audit row",
            "INSERT INTO starrocks_audit_db__.starrocks_audit_tbl__ (queryId, `timestamp`)"
            " VALUES ('x', NOW())",
        ),
        ("writes no alert", "INSERT INTO pp_watch.alerts (alert_key) VALUES ('x')"),
        ("grants nothing", f"GRANT pp_finance TO USER {TEST_AGENT}"),
    ]:  # fmt: skip
        cur = conn.cursor()
        try:
            cur.execute(sql)
            if cur.with_rows:
                cur.fetchall()
            check(False, f"pp_health {label}", "the statement ran")
        except Exception as e:  # noqa: BLE001 (checked: it must be a privilege refusal)
            check("Access denied" in str(e), f"pp_health {label}", f"other refusal: {e}")
    conn.close()

    print("\n-- the canary guard --")
    names = canaries()
    check(len(names) > 100, f"canaries read from the source files ({len(names)} names)")
    page = render(results, utcnow())
    check(not canary_hits(page, names), "the real page holds no canary")
    one = sorted(names)[0]
    check(
        canary_hits(page + f"\n| {one} |", names) == [one], "a page with a merchant name is refused"
    )

    print(f"\n{'ALL PASSED' if not FAILED else f'{len(FAILED)} FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
