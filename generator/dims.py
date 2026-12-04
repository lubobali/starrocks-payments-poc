"""Dimension tables: processors, pricing plans, interchange, agents, merchants, and a card pool.

Everything is fictional. Names are made from word lists; e-mail addresses use the reserved
.example domain; bank accounts are random tokens. No real company, person or card.
"""

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pyarrow as pa

from generator import money

BRANDS = np.array(["visa", "mastercard", "amex", "discover"])
BRAND_WEIGHTS = np.array([0.55, 0.28, 0.10, 0.07])
# First digits of each brand's range; the rest of the 6-digit BIN is random.
BIN_PREFIXES = {
    "visa": ["4"],
    "mastercard": ["51", "52", "53", "54", "55"],
    "amex": ["34", "37"],
    "discover": ["6011"],
}

RESTAURANT, RETAIL = 0, 1
MCC = {RESTAURANT: "5812", RETAIL: "5999"}

_ADJ = [
    "Copper",
    "Golden",
    "Little",
    "Blue",
    "Maple",
    "Silver",
    "Rustic",
    "Sunny",
    "Olive",
    "Harbor",
    "Cedar",
    "Velvet",
    "Lucky",
    "Corner",
    "Urban",
    "Prairie",
    "Juniper",
    "Willow",
]
_NOUN = [
    "Spoon",
    "Kettle",
    "Fork",
    "Lantern",
    "Pepper",
    "Basil",
    "Anchor",
    "Sparrow",
    "Acorn",
    "Barrel",
    "Thistle",
    "Pine",
    "Clover",
    "Pebble",
    "Ember",
    "Saffron",
    "Fern",
    "Otter",
]
_REST = ["Bistro", "Diner", "Kitchen", "Grill", "Cafe", "Taqueria", "Noodle Bar", "Pizzeria"]
_SHOP = ["Market", "Goods", "Supply", "Boutique", "Outfitters", "Hardware", "Books", "Florist"]
_FIRST = [
    "Maria",
    "Tom",
    "Aisha",
    "Daniel",
    "Priya",
    "Lucas",
    "Mei",
    "Omar",
    "Sofia",
    "Ben",
    "Grace",
    "Ivan",
    "Nora",
    "Raj",
    "Elena",
    "Sam",
    "Hana",
    "Leo",
    "Zoe",
    "Kofi",
]
_LAST = [
    "Alvarez",
    "Brooks",
    "Chen",
    "Dubois",
    "Evans",
    "Fischer",
    "Garcia",
    "Hughes",
    "Ito",
    "Jensen",
    "Kowalski",
    "Lopez",
    "Moreau",
    "Nguyen",
    "Okafor",
    "Patel",
    "Quinn",
    "Rossi",
]
_CITIES = [
    ("Chicago", "IL"),
    ("Austin", "TX"),
    ("Denver", "CO"),
    ("Portland", "OR"),
    ("Atlanta", "GA"),
    ("Phoenix", "AZ"),
    ("Columbus", "OH"),
    ("Raleigh", "NC"),
    ("Nashville", "TN"),
    ("Madison", "WI"),
    ("Tampa", "FL"),
    ("Boise", "ID"),
]


@dataclass
class Dims:
    merchant_id: np.ndarray  # int64
    merchant_agent: np.ndarray  # index into agents
    merchant_processor: np.ndarray  # processor_id (1..3)
    merchant_plan: np.ndarray  # plan_id (1..3)
    merchant_category: np.ndarray  # RESTAURANT / RETAIL
    merchant_weight: np.ndarray  # share of transactions (sums to 1)
    agent_id: np.ndarray  # int64
    agent_split_bps: np.ndarray  # int64
    tables: dict  # name -> pyarrow.Table


@dataclass
class CardPool:
    token: pa.Array
    brand: pa.Array
    bin: pa.Array
    last4: pa.Array
    brand_idx: np.ndarray


def _hex_tokens(rng, prefix: str, n: int) -> list[str]:
    hi = rng.integers(0, 2**63, n, dtype=np.int64)
    lo = rng.integers(0, 2**63, n, dtype=np.int64)
    return [f"{prefix}{a:016x}{b:08x}"[: len(prefix) + 24] for a, b in zip(hi, lo, strict=True)]


def make_dims(n_merchants: int, n_agents: int, start: date, rng) -> Dims:
    if n_agents > n_merchants:
        raise ValueError("need at least one merchant per agent")

    # Agents: commission split 30%-50% in 2.5% steps.
    agent_id = np.arange(1, n_agents + 1, dtype=np.int64)
    split = rng.integers(0, 9, n_agents, dtype=np.int64) * 250 + 3000
    first = rng.choice(_FIRST, n_agents)
    last = rng.choice(_LAST, n_agents)
    agents = pa.table(
        {
            "agent_id": agent_id,
            "agent_name": [f"{f} {lname}" for f, lname in zip(first, last, strict=True)],
            "agent_email": [
                f"{f.lower()}.{lname.lower()}.{i}@agents.pennyperfect.example"
                for f, lname, i in zip(first, last, agent_id, strict=True)
            ],
            "db_user": [f"agent_{i:04d}" for i in agent_id],
            "commission_split_bps": split,
            "status": ["active"] * n_agents,
        }
    )

    # Merchants: skewed sizes (a few big ones), 70% restaurants, one agent, processor and plan each.
    merchant_id = np.arange(100001, 100001 + n_merchants, dtype=np.int64)
    weight = rng.pareto(1.16, n_merchants) + 1.0
    weight = weight / weight.sum()
    category = np.where(rng.random(n_merchants) < 0.7, RESTAURANT, RETAIL)
    plan = np.where(category == RESTAURANT, 1, 2)
    big = weight >= np.quantile(weight, 0.98)
    plan = np.where(big, 3, plan).astype(np.int64)
    processor = rng.choice([1, 2, 3], n_merchants, p=[0.45, 0.35, 0.20]).astype(np.int64)
    agent_weight = rng.pareto(1.5, n_agents) + 1.0
    merchant_agent = rng.choice(n_agents, n_merchants, p=agent_weight / agent_weight.sum())
    merchant_agent[:n_agents] = np.arange(n_agents)  # every agent has at least one merchant
    city = rng.integers(0, len(_CITIES), n_merchants)
    kind = [_REST if c == RESTAURANT else _SHOP for c in category]
    names = [f"{rng.choice(_ADJ)} {rng.choice(_NOUN)} {rng.choice(k)}" for k in kind]
    signup = [start - timedelta(days=int(d)) for d in rng.integers(30, 2000, n_merchants)]
    merchants = pa.table(
        {
            "merchant_id": merchant_id,
            "merchant_name": names,
            "mcc": [MCC[c] for c in category],
            "city": [_CITIES[i][0] for i in city],
            "state": [_CITIES[i][1] for i in city],
            "agent_id": agent_id[merchant_agent],
            "processor_id": processor,
            "pricing_plan_id": plan,
            "signup_date": pa.array(signup, pa.date32()),
            "status": ["active"] * n_merchants,
            "bank_account_token": _hex_tokens(rng, "bnk_", n_merchants),
            "bank_account_last4": [f"{x:04d}" for x in rng.integers(0, 10000, n_merchants)],
        }
    )

    processors = pa.table(
        {
            "processor_id": pa.array(list(money.PROCESSORS), pa.int64()),
            "processor_name": [v[0] for v in money.PROCESSORS.values()],
            "markup_bps": pa.array([v[1] for v in money.PROCESSORS.values()], pa.int64()),
            "share_bps": pa.array([v[2] for v in money.PROCESSORS.values()], pa.int64()),
            "chargeback_cost_cents": pa.array(
                [v[3] for v in money.PROCESSORS.values()], pa.int64()
            ),
        }
    )
    plans = pa.table(
        {
            "pricing_plan_id": pa.array(list(money.PLANS), pa.int64()),
            "plan_name": [v[0] for v in money.PLANS.values()],
            "percent_bps": pa.array([v[1] for v in money.PLANS.values()], pa.int64()),
            "fixed_fee_cents": pa.array([v[2] for v in money.PLANS.values()], pa.int64()),
            "chargeback_fee_cents": pa.array([v[3] for v in money.PLANS.values()], pa.int64()),
            "valid_from": pa.array([date(2024, 1, 1)] * len(money.PLANS), pa.date32()),
        }
    )
    interchange = pa.table(
        {
            "card_brand": list(money.INTERCHANGE),
            "percent_bps": pa.array([v[0] for v in money.INTERCHANGE.values()], pa.int64()),
            "fixed_cents": pa.array([v[1] for v in money.INTERCHANGE.values()], pa.int64()),
        }
    )

    return Dims(
        merchant_id=merchant_id,
        merchant_agent=merchant_agent,
        merchant_processor=processor,
        merchant_plan=plan,
        merchant_category=category,
        merchant_weight=weight,
        agent_id=agent_id,
        agent_split_bps=split,
        tables={
            "dim_merchant": merchants,
            "dim_agent": agents,
            "dim_processor": processors,
            "dim_pricing_plan": plans,
            "dim_interchange": interchange,
        },
    )


def make_card_pool(n_cards: int, rng) -> CardPool:
    """Cards that shoppers reuse. Only token, brand, 6-digit BIN and last 4: never a full number."""
    brand_idx = rng.choice(len(BRANDS), n_cards, p=BRAND_WEIGHTS)
    bins = []
    for b in brand_idx:
        prefix = rng.choice(BIN_PREFIXES[BRANDS[b]])
        rest = rng.integers(0, 10, 6 - len(prefix))
        bins.append(prefix + "".join(str(d) for d in rest))
    return CardPool(
        token=pa.array(_hex_tokens(rng, "tok_", n_cards)),
        brand=pa.array(BRANDS[brand_idx].tolist()),
        bin=pa.array(bins),
        last4=pa.array([f"{x:04d}" for x in rng.integers(0, 10000, n_cards)]),
        brand_idx=brand_idx,
    )
