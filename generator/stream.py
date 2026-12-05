"""Live card transactions for the Routine Load stream (card 2.4).

Sends JSON sales and refunds to Redpanda (Kafka API) as they "happen", for the same merchants,
agents and card pool as the batch data (same seed), so every streamed row joins the dimensions.

    uv run python -m generator.stream --seconds 60            # ~25 a second, the normal rate
    uv run python -m generator.stream --seconds 60 --rate 250 # burst
    uv run python -m generator.stream --bad 50                # bad messages, for the paused drill

Rules:
- txn_ts is the real UTC time now, as a "YYYY-MM-DD HH:MM:SS" string: no epoch numbers, so no
  time-zone function touches it on load.
- Stream ids start at 1,000,000,000,000 (STREAM_BASE), so a live row can never overwrite one of
  the batch rows in the Primary Key table. Each run starts at STREAM_BASE + its start second x 1M.
- Message key = merchant_id: one merchant's events stay in order inside one partition.
- Card data follows docs/adr/0001-card-data.md: token, last 4, brand, BIN. Never a card number.
"""

import argparse
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import numpy as np

from generator import money
from generator.dims import CardPool, Dims, make_card_pool, make_dims

STREAM_BASE = 1_000_000_000_000
TOPIC = "pp.transactions"
BOOTSTRAP = "127.0.0.1:19092"
REFUND_RATE = 0.02
TS_FORMAT = "%Y-%m-%d %H:%M:%S"


def load_dims(merchants: int = 5000, agents: int = 300, seed: int = 42) -> tuple[Dims, CardPool]:
    """The same dimensions and card pool as generator.cli.generate with the same arguments."""
    rng = np.random.default_rng(seed)
    dims = make_dims(merchants, agents, date(2026, 10, 1), rng)
    cards = make_card_pool(max(1000, merchants * 40), rng)
    return dims, cards


def first_id_for(now: datetime) -> int:
    return STREAM_BASE + int(now.timestamp()) * 1_000_000


@dataclass
class Producer:
    """Builds messages; keeps recent sales so refunds point at a real streamed sale."""

    dims: Dims
    cards: CardPool
    rng: np.random.Generator
    next_id: int
    recent_sales: list = field(default_factory=list)

    def _row(self, merchant: int, card: int, now: datetime) -> dict:
        d, c = self.dims, self.cards
        return {
            "txn_id": self.next_id,
            "txn_date": now.strftime("%Y-%m-%d"),
            "txn_ts": now.strftime(TS_FORMAT),
            "merchant_id": int(d.merchant_id[merchant]),
            "processor_id": int(d.merchant_processor[merchant]),
            "agent_id": int(d.agent_id[d.merchant_agent[merchant]]),
            "currency": "USD",
            "card_token": c.token[card].as_py(),
            "card_last4": c.last4[card].as_py(),
            "card_brand": c.brand[card].as_py(),
            "card_bin": c.bin[card].as_py(),
        }

    def message(self, now: datetime) -> dict:
        if self.recent_sales and self.rng.random() < REFUND_RATE:
            sale = self.recent_sales.pop(int(self.rng.integers(len(self.recent_sales))))
            m = self._row(sale["merchant"], sale["card"], now)
            amount = sale["amount"]
            if self.rng.random() < 0.3:  # partial refund, same rounding rule as the batch data
                amount = int(
                    money.div_round(amount * int(self.rng.integers(2000, 9001)), money.BPS)
                )
            m.update(txn_type=money.REFUND, amount_cents=-amount, original_txn_id=sale["txn_id"])
        else:
            merchant = int(self.rng.choice(len(self.dims.merchant_id), p=self.dims.merchant_weight))
            card = int(self.rng.integers(len(self.cards.token)))
            amount = int(
                np.clip(np.rint(2800 * np.exp(0.7 * self.rng.standard_normal())), 100, 500000)
            )
            m = self._row(merchant, card, now)
            m.update(txn_type=money.SALE, amount_cents=amount, original_txn_id=None)
            self.recent_sales.append(
                {"txn_id": m["txn_id"], "merchant": merchant, "card": card, "amount": amount}
            )
            del self.recent_sales[:-1000]
        self.next_id += 1
        return m


def bad_messages(n: int, good: dict) -> list[bytes]:
    """Broken messages of the kinds a real upstream bug sends (for the paused-job drill)."""
    kinds = [
        lambda m: {**m, "amount_cents": "12.50"},  # amount as text
        lambda m: {k: v for k, v in m.items() if k != "txn_id"},  # key field missing
        lambda m: {**m, "txn_ts": "31/10/2026 23:59"},  # wrong date format
    ]
    out = []
    for i in range(n):
        if i % 4 == 3:
            out.append(json.dumps(good).encode()[:40])  # cut off halfway
        else:
            out.append(json.dumps(kinds[i % 4](good)).encode())
    return out


def kafka_producer(bootstrap: str = BOOTSTRAP):
    from confluent_kafka import Producer as KafkaProducer

    # acks=all + idempotence: the broker never stores a message twice because of a retry.
    return KafkaProducer(
        {"bootstrap.servers": bootstrap, "acks": "all", "enable.idempotence": True}
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--rate", type=float, default=25, help="messages per second (normal ~25)")
    p.add_argument("--bad", type=int, default=0, help="send this many bad messages and stop")
    p.add_argument("--topic", default=TOPIC)
    p.add_argument("--seed", type=int, default=42)
    a = p.parse_args()

    dims, cards = load_dims(seed=a.seed)
    now = datetime.now(UTC)
    prod = Producer(dims, cards, np.random.default_rng(int(now.timestamp())), first_id_for(now))
    kp = kafka_producer()
    failed = []

    def report(err, _msg):
        if err is not None:
            failed.append(str(err))

    if a.bad:
        for b in bad_messages(a.bad, prod.message(now)):
            kp.produce(a.topic, b, key=b"bad", on_delivery=report)
        kp.flush(30)
        print(json.dumps({"bad_sent": a.bad - len(failed), "failed": len(failed)}))
        return

    sent, t0 = 0, time.monotonic()
    while (elapsed := time.monotonic() - t0) < a.seconds:
        due = int(elapsed * a.rate) + 1
        while sent < due:
            m = prod.message(datetime.now(UTC))
            kp.produce(
                a.topic,
                json.dumps(m).encode(),
                key=str(m["merchant_id"]).encode(),
                on_delivery=report,
            )
            sent += 1
        kp.poll(0)
        time.sleep(0.01)
    kp.flush(30)
    print(
        json.dumps(
            {
                "sent": sent - len(failed),
                "failed": len(failed),
                "first_txn_id": prod.next_id - sent,
                "last_txn_id": prod.next_id - 1,
                "seconds": float(f"{time.monotonic() - t0:.1f}"),
            }
        )
    )


if __name__ == "__main__":
    main()
