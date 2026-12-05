"""No silent loss: every message in the topic is loaded, rejected (counted), or still waiting.

    uv run python scripts/stream_check.py [--reviewed N] [job]

sent      = messages in the topic (high watermark - log start, per partition)
consumed  = messages the job has read (Progress offsets)
counted   = loaded + rejected (errorRows) + filtered by WHERE (unselectedRows)
uncounted = consumed - counted   <- must be 0. Cut-off JSON lands here on 4.1.8 (card 2.4 tests).
lag       = sent - consumed      <- waiting in Redpanda, not lost (kept 7 days)
Exit code 1 if anything is uncounted, unless exactly N were already found and reviewed
(scripts/find_unparseable.py, docs/runbook.md).
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STREAM_BASE = 1_000_000_000_000


def sql(query: str) -> str:
    return subprocess.run(
        [str(ROOT / "scripts" / "sr_sql.sh"), "-D", "pennyperfect", "-e", query],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip


def job_status(job: str) -> dict:
    out = sql(f"SHOW ROUTINE LOAD FOR {job}\\G")
    fields = dict(re.findall(r"^\s*(\w+): (.*)$", out, re.M))
    return {
        "state": fields["State"],
        "stat": json.loads(fields["Statistic"]),
        "progress": json.loads(fields["Progress"]),
        "topic": json.loads(fields["DataSourceProperties"])["topic"],
        "reason": fields.get("ReasonOfStateChanged", ""),
        "error_log": fields.get("ErrorLogUrls", ""),
    }


def topic_offsets(topic: str) -> dict[str, tuple[int, int]]:
    docker = shutil.which("docker") or "docker"
    out = subprocess.run(
        [docker, "exec", "pennyperfect-redpanda", "rpk", "topic", "describe", topic, "-p"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    rows = [line.split() for line in out.splitlines()[1:] if line.strip()]
    return {r[0]: (int(r[4]), int(r[5])) for r in rows}  # partition: (log start, high watermark)


def check(job: str = "pp_transactions_stream") -> dict:
    j = job_status(job)
    offsets = topic_offsets(j["topic"])
    sent = sum(hi - lo for lo, hi in offsets.values())
    # Progress holds the last consumed offset per partition ("OFFSET_BEGINNING" = none yet).
    consumed = sum(
        int(j["progress"][p]) + 1 - lo
        for p, (lo, _) in offsets.items()
        if str(j["progress"].get(p, "")).isdigit()
    )
    s = j["stat"]
    counted = s["loadedRows"] + s["errorRows"] + s["unselectedRows"]
    rows = int(
        sql(f"SELECT count(*) FROM fact_transactions WHERE txn_id >= {STREAM_BASE}").split()[-1]
    )
    return {
        "state": j["state"],
        "sent": sent,
        "consumed": consumed,
        "lag": sent - consumed,
        "loaded": s["loadedRows"],
        "rejected": s["errorRows"],
        "filtered": s["unselectedRows"],
        "uncounted": consumed - counted,
        "stream_rows_in_table": rows,
        "reason": j["reason"],
        "error_log": j["error_log"],
    }


def main() -> int:
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("job", nargs="?", default="pp_transactions_stream")
    p.add_argument("--reviewed", type=int, default=0, help="uncounted messages already reviewed")
    a = p.parse_args()
    r = check(a.job)
    for k, v in r.items():
        if v not in ("", None):
            print(f"{k:22} {v}")
    if r["uncounted"] and r["uncounted"] == a.reviewed:
        print(f"OK: {a.reviewed} uncounted message(s), all found and reviewed")
        return 0
    if r["uncounted"]:
        print(f"FAIL: {r['uncounted']} message(s) read but counted nowhere (cut-off JSON?)")
        return 1
    print("OK: sent = loaded + rejected + filtered + waiting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
