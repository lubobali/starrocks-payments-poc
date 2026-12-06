"""Expected answers from the Python truth, not from the SQL under test (card 4.1).

The generator's control_totals.parquet holds the Python money rules per month x processor x
merchant x agent (generator/money.py). Card 3.3 proved it equals StarRocks and DuckDB to the cent.
Every number here is a sum of those rounded lines, the same rule the tools follow. The tools are
compared with this in `make tools-check`, and the eval's known answers come from here.
"""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pyarrow.parquet as pq

from generator.money import div_round

ROOT = Path(__file__).resolve().parents[1]
SETS = ("history", "full")  # closed months: Dec 2025 - Sep 2026, Oct - Nov 2026
FIELDS = (
    "txn_count",
    "sales_cents",
    "refunds_cents",
    "chargebacks_cents",
    "residual_cents",
    "commission_cents",
)


@dataclass
class Truth:
    lines: dict  # (db_user, month 'YYYY-MM', processor_id, merchant_id) -> {field: cents}
    processor_names: dict[int, str]
    merchant_names: dict[int, str]
    merchant_agent: dict[int, str]  # merchant_id -> db_user
    months: list[str]
    agents: list[str]

    def __post_init__(self) -> None:
        self._index: dict = defaultdict(list)
        for k, v in self.lines.items():
            self._index[(k[0], k[1])].append((k, v))

    def _lines(self, agent: str, month: str):
        return self._index.get((agent, month), [])

    def earnings(self, agent: str, month: str) -> dict | None:
        rows = self._lines(agent, month)
        if not rows:
            return None
        out = {f: sum(v[f] for _, v in rows) for f in FIELDS}
        return {
            "merchants": len({k[3] for k, _ in rows}),
            "transactions": out["txn_count"],
            **{f: out[f] for f in FIELDS if f != "txn_count"},
        }

    def by_processor(self, agent: str, month: str) -> list[dict]:
        acc: dict = defaultdict(lambda: dict.fromkeys(FIELDS, 0))
        for k, v in self._lines(agent, month):
            for f in FIELDS:
                acc[k[2]][f] += v[f]
        return [
            {
                "processor_id": p,
                "processor_name": self.processor_names[p],
                "transactions": a["txn_count"],
                "sales_cents": a["sales_cents"],
                "residual_cents": a["residual_cents"],
                "commission_cents": a["commission_cents"],
            }
            for p, a in sorted(acc.items())
        ]

    def top_merchants(self, agent: str, month: str, n: int) -> list[dict]:
        acc: dict = defaultdict(lambda: dict.fromkeys(FIELDS, 0))
        for k, v in self._lines(agent, month):
            for f in FIELDS:
                acc[k[3]][f] += v[f]
        ranked = sorted(acc.items(), key=lambda kv: (-kv[1]["commission_cents"], kv[0]))
        return [
            {
                "merchant_id": m,
                "merchant_name_untrusted": self.merchant_names[m],
                "transactions": a["txn_count"],
                "sales_cents": a["sales_cents"],
                "commission_cents": a["commission_cents"],
            }
            for m, a in ranked[:n]
        ]

    def trend(self, agent: str, first: str, last: str) -> list[dict]:
        out = []
        for m in self.months:
            if first <= m <= last and (e := self.earnings(agent, m)):
                out.append(
                    {
                        "month": m,
                        "transactions": e["transactions"],
                        "residual_cents": e["residual_cents"],
                        "commission_cents": e["commission_cents"],
                    }
                )
        return out

    def compare(self, agent: str, a: str, b: str) -> dict | None:
        ea, eb = self.earnings(agent, a), self.earnings(agent, b)
        if ea is None and eb is None:
            return None
        z = {"merchants": 0, "transactions": 0, "residual_cents": 0, "commission_cents": 0}
        ea, eb = ea or z, eb or z
        ca, cb = ea["commission_cents"], eb["commission_cents"]
        return {
            "merchants_a": ea["merchants"],
            "merchants_b": eb["merchants"],
            "transactions_a": ea["transactions"],
            "transactions_b": eb["transactions"],
            "residual_a_cents": ea["residual_cents"],
            "residual_b_cents": eb["residual_cents"],
            "residual_change_cents": eb["residual_cents"] - ea["residual_cents"],
            "commission_a_cents": ca,
            "commission_b_cents": cb,
            "commission_change_cents": cb - ca,
            "commission_change_bps": div_round((cb - ca) * 10000, ca) if ca > 0 else None,
        }


def load_truth(data: Path = ROOT / "data") -> Truth:
    dims = data / "full"
    agents = {
        r["agent_id"]: r["db_user"] for r in pq.read_table(dims / "dim_agent.parquet").to_pylist()
    }
    procs = {
        r["processor_id"]: r["processor_name"]
        for r in pq.read_table(dims / "dim_processor.parquet").to_pylist()
    }
    merchants = pq.read_table(
        dims / "dim_merchant.parquet", columns=["merchant_id", "merchant_name", "agent_id"]
    ).to_pylist()
    lines: dict = {}
    months: set[str] = set()
    for s in SETS:
        for r in pq.read_table(data / s / "control_totals.parquet").to_pylist():
            key = (agents[r["agent_id"]], r["month"], r["processor_id"], r["merchant_id"])
            if key in lines:
                raise ValueError(f"duplicate control total line {key}")
            lines[key] = {f: r[f] for f in FIELDS}
            months.add(r["month"])
    return Truth(
        lines=lines,
        processor_names=procs,
        merchant_names={m["merchant_id"]: m["merchant_name"] for m in merchants},
        merchant_agent={m["merchant_id"]: agents[m["agent_id"]] for m in merchants},
        months=sorted(months),
        agents=sorted(set(agents.values())),
    )
