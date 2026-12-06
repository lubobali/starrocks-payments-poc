"""No silent loss: every message in the topic is loaded, rejected (counted), or still waiting.

    uv run python scripts/stream_check.py [--reviewed N] [job]

Per generation of the job (pennyperfect.ops_stream_jobs, card 3.2; one generation if the table is
empty, from the start of the topic):
consumed  = messages the job has read: Progress (last read offset) + 1 - its start offset
counted   = loaded + rejected (errorRows) + filtered by WHERE (unselectedRows)
uncounted = consumed - counted   <- must be 0. Cut-off JSON lands here on 4.1.8 (card 2.4 tests).
Then for the running job:
lag       = high watermark - next offset to read   <- waiting in Redpanda, not lost (kept 7 days)
Stopped generations use the counts recorded when they were stopped, and their own reviewed count.
Start offsets come from the history, not from the topic's log start, so the check stays right after
the 7-day retention removes old messages.
Exit code 1 if anything is uncounted that was not found and reviewed (--reviewed N for the running
job; scripts/find_unparseable.py, docs/runbook.md).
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


def history() -> list[dict]:
    out = sql(
        "SELECT generation, job_name, created_by, start_offsets, end_offsets, loaded_rows, "
        "rejected_rows, filtered_rows, reviewed_uncounted FROM ops_stream_jobs ORDER BY generation"
    )
    rows = [line.split("\t") for line in out.splitlines()[1:]]
    keys = ["generation", "job_name", "created_by", "start", "end", "loaded", "rejected",
            "filtered", "reviewed"]  # fmt: skip
    return [dict(zip(keys, r, strict=True)) for r in rows]


def read_count(start: dict, last: dict) -> int:
    """Messages read from start (first offset) to last (last read offset), per partition."""
    return sum(
        int(last[p]) + 1 - int(s) for p, s in start.items() if str(last.get(p, "")).isdigit()
    )


def check(job: str = "pp_transactions_stream", reviewed: int = 0) -> dict:
    j = job_status(job)
    offsets = topic_offsets(j["topic"])
    gens = history()
    running = gens[-1] if gens and gens[-1]["end"] == "NULL" else None
    stopped = [g for g in gens if g["end"] != "NULL"]
    start = json.loads(running["start"]) if running else {p: lo for p, (lo, _) in offsets.items()}

    consumed = read_count(start, j["progress"])
    s = j["stat"]
    counted = s["loadedRows"] + s["errorRows"] + s["unselectedRows"]
    next_offset = {
        p: int(j["progress"][p]) + 1 if str(j["progress"].get(p, "")).isdigit() else int(start[p])
        for p in start
    }
    lag = sum(hi - next_offset[p] for p, (_, hi) in offsets.items())

    earlier = []
    for g in stopped:
        read = read_count(json.loads(g["start"]), json.loads(g["end"]))
        cnt = int(g["loaded"]) + int(g["rejected"]) + int(g["filtered"])
        earlier.append({
            "generation": int(g["generation"]), "user": g["created_by"], "consumed": read,
            "loaded": int(g["loaded"]), "rejected": int(g["rejected"]),
            "uncounted": read - cnt, "reviewed": int(g["reviewed"]),
        })  # fmt: skip
    rows = int(
        sql(f"SELECT count(*) FROM fact_transactions WHERE txn_id >= {STREAM_BASE}").split()[-1]
    )
    return {
        "state": j["state"],
        "generation": int(running["generation"]) if running else 1,
        "runs_as": running["created_by"] if running else "",
        "sent": sum(hi - lo for lo, hi in offsets.values()),
        "consumed": consumed,
        "lag": lag,
        "loaded": s["loadedRows"],
        "rejected": s["errorRows"],
        "filtered": s["unselectedRows"],
        "uncounted": consumed - counted,
        "stream_rows_in_table": rows,
        "reason": j["reason"],
        "error_log": j["error_log"],
        "earlier_generations": earlier,
    }


def main() -> int:
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("job", nargs="?", default="pp_transactions_stream")
    p.add_argument("--reviewed", type=int, default=0, help="uncounted messages already reviewed")
    a = p.parse_args()
    r = check(a.job, a.reviewed)
    for k, v in r.items():
        if k != "earlier_generations" and v not in ("", None):
            print(f"{k:22} {v}")
    failed = False
    for g in r["earlier_generations"]:
        ok = g["uncounted"] == g["reviewed"]
        failed |= not ok
        print(f"{'ok  ' if ok else 'FAIL'} generation {g['generation']} (ran as {g['user']}): "
              f"consumed {g['consumed']} = loaded {g['loaded']} + rejected {g['rejected']} "
              f"+ uncounted {g['uncounted']} (reviewed {g['reviewed']})")  # fmt: skip
    if r["uncounted"] and r["uncounted"] == a.reviewed:
        print(f"OK: {a.reviewed} uncounted message(s), all found and reviewed")
    elif r["uncounted"]:
        print(f"FAIL: {r['uncounted']} message(s) read but counted nowhere (cut-off JSON?)")
        failed = True
    else:
        print("OK: sent = loaded + rejected + filtered + waiting")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
