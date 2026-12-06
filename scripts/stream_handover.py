"""Replace the Routine Load job with a new one that runs as another user, losing nothing (card 3.2).

    uv run python scripts/stream_handover.py --to-user pp_loader --reviewed 7

A Routine Load job runs as the user who created it, and that cannot be changed. So: pause the job,
read the last offset it read in every partition and its final counts, record them in
pennyperfect.ops_stream_jobs, stop it, and create the same job (sql/06_routine_load.sql) as the new
user, starting at the next offset of every partition. Messages that arrive in between wait in
Redpanda. No message is read twice, and if one were, the Primary Key table would ignore it.
--reviewed: uncounted messages of the old job that were already found and reviewed (runbook).
Then: uv run python scripts/stream_check.py   (checks every generation)
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stream_check  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JOB = "pp_transactions_stream"
SR_SQL = str(ROOT / "scripts" / "sr_sql.sh")


def sql(query: str, user: str = "root") -> str:
    return subprocess.run(
        [SR_SQL, "-D", "pennyperfect", "-N", "-B", "-e", query],
        capture_output=True, text=True, check=True, env={**os.environ, "SR_USER": user},
    ).stdout  # fmt: skip


def q(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--to-user", required=True)
    p.add_argument("--reviewed", type=int, default=0)
    p.add_argument("--note", default="moved off root to the loader user (card 3.2)")
    a = p.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,63}", a.to_user):
        print("bad user name", file=sys.stderr)
        return 1

    j = stream_check.job_status(JOB)
    gens = stream_check.history()
    topic_lo = {p: lo for p, (lo, _) in stream_check.topic_offsets(j["topic"]).items()}
    if gens and gens[-1]["end"] == "NULL":
        gen, start, created_by = (
            int(gens[-1]["generation"]),
            gens[-1]["start"],
            gens[-1]["created_by"],
        )
    else:  # first handover: generation 1 read the topic from its first offset
        gen, start, created_by = 1, json.dumps(topic_lo), "root"

    print(f"pausing {JOB} (generation {gen}, runs as {created_by})")
    sql(f"PAUSE ROUTINE LOAD FOR {JOB}")
    last = None
    for _ in range(30):  # wait until PAUSED and the progress stops moving
        time.sleep(2)
        j = stream_check.job_status(JOB)
        if j["state"] == "PAUSED" and j["progress"] == last:
            break
        last = j["progress"]
    else:
        print("job did not settle; resuming it, nothing changed", file=sys.stderr)
        sql(f"RESUME ROUTINE LOAD FOR {JOB}")
        return 1
    end, s = j["progress"], j["stat"]
    if not all(str(v).isdigit() for v in end.values()):
        print(f"progress not numeric ({end}); resuming, nothing changed", file=sys.stderr)
        sql(f"RESUME ROUTINE LOAD FOR {JOB}")
        return 1
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    if gen == 1 and not gens:
        sql("INSERT INTO ops_stream_jobs VALUES (1, " + ", ".join([
            q(JOB), q(created_by), q(j["topic"]), q(start), "NULL", "NULL", "NULL", "NULL", "0",
            q(now), "NULL", q("created in card 2.4; start = first offset of the topic"),
        ]) + ")")  # fmt: skip
    sql(
        f"UPDATE ops_stream_jobs SET end_offsets = {q(json.dumps(end))}, "
        f"loaded_rows = {s['loadedRows']}, rejected_rows = {s['errorRows']}, "
        f"filtered_rows = {s['unselectedRows']}, reviewed_uncounted = {a.reviewed}, "
        f"stopped_at = {q(now)} WHERE generation = {gen}"
    )
    print(f"recorded generation {gen}: last offsets {end}, loaded {s['loadedRows']}, "
          f"rejected {s['errorRows']}")  # fmt: skip
    sql(f"STOP ROUTINE LOAD FOR {JOB}")

    nxt = {p: int(v) + 1 for p, v in sorted(end.items())}
    ddl = (ROOT / "sql" / "06_routine_load.sql").read_text()
    default = '"property.kafka_default_offsets" = "OFFSET_BEGINNING"'
    if default not in ddl:
        print("sql/06_routine_load.sql changed: update this script", file=sys.stderr)
        return 1
    offsets = ",".join(str(v) for v in nxt.values())
    ddl = ddl.replace(
        default, f'"kafka_partitions" = "{",".join(nxt)}",\n    "kafka_offsets" = "{offsets}"'
    )
    subprocess.run([SR_SQL, "-D", "pennyperfect"], input=ddl, text=True, check=True,
                   env={**os.environ, "SR_USER": a.to_user})  # fmt: skip
    sql("INSERT INTO ops_stream_jobs VALUES (" + ", ".join([
        str(gen + 1), q(JOB), q(a.to_user), q(j["topic"]), q(json.dumps(nxt)), "NULL", "NULL",
        "NULL", "NULL", "0", q(now), "NULL", q(a.note)]) + ")")  # fmt: skip
    for _ in range(15):
        time.sleep(2)
        state = stream_check.job_status(JOB)["state"]
        if state == "RUNNING":
            break
    print(f"generation {gen + 1} created as {a.to_user}, starting at {nxt}: {state}")
    return 0 if state == "RUNNING" else 1


if __name__ == "__main__":
    sys.exit(main())
