"""Freshness: how long from "sent to Redpanda" until a transaction can be queried in StarRocks.

    uv run python scripts/freshness.py --probes 120 --every 1.5

Sends marked transactions (normal messages; their ids are remembered) while the normal stream
runs, polls StarRocks, and prints p50 / p95 / worst. Target: success criterion 3, < 5 minutes.
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from generator.stream import (  # noqa: E402
    TOPIC,
    Producer,
    first_id_for,
    kafka_producer,
    load_dims,
)


def visible(ids: list[int]) -> set[int]:
    q = f"SELECT txn_id FROM fact_transactions WHERE txn_id IN ({','.join(map(str, ids))})"
    out = subprocess.run(
        [str(ROOT / "scripts" / "sr_sql.sh"), "-D", "pennyperfect", "-N", "-e", q],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return {int(x) for x in out.split()}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--probes", type=int, default=120)
    p.add_argument("--every", type=float, default=1.5, help="seconds between probes")
    p.add_argument("--timeout", type=float, default=300)
    a = p.parse_args()

    dims, cards = load_dims()
    now = datetime.now(UTC)
    # A different id block from the normal producer: +500,000 inside this second's block.
    prod = Producer(dims, cards, np.random.default_rng(99), first_id_for(now) + 500_000)
    kp = kafka_producer()
    sent_at: dict[int, float] = {}
    seen_at: dict[int, float] = {}
    t_end_send = time.monotonic() + a.probes * a.every
    next_send = time.monotonic()
    while len(seen_at) < a.probes:
        t = time.monotonic()
        if len(sent_at) < a.probes and t >= next_send:
            m = prod.message(datetime.now(UTC))
            kp.produce(TOPIC, json.dumps(m).encode(), key=str(m["merchant_id"]).encode())
            kp.flush(10)
            sent_at[m["txn_id"]] = time.monotonic()
            next_send += a.every
        waiting = [i for i in sent_at if i not in seen_at]
        if waiting:
            now_t = time.monotonic()
            for i in visible(waiting):
                seen_at[i] = now_t
        if time.monotonic() > t_end_send + a.timeout:
            break
        time.sleep(0.25)

    lat = np.array([seen_at[i] - sent_at[i] for i in seen_at])
    missing = len(sent_at) - len(seen_at)
    print(
        json.dumps(
            {
                "probes": len(sent_at),
                "seen": len(seen_at),
                "missing": missing,
                "p50_s": round(float(np.percentile(lat, 50)), 1),
                "p95_s": round(float(np.percentile(lat, 95)), 1),
                "worst_s": round(float(lat.max()), 1),
                "target_s": 300,
                "pass": bool(missing == 0 and lat.max() < 300),
            }
        )
    )


if __name__ == "__main__":
    main()
