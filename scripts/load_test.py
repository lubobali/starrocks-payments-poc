#!/usr/bin/env python3
"""300 AI agents at once on live data (card 5.1): make load-test.

    uv run python scripts/load_test.py --layer full --shape steady --minutes 5
    uv run python scripts/load_test.py --layer full --shape burst
    uv run python scripts/load_test.py --layer full --shape steady --sql-agents 60   (mixed)
    uv run python scripts/load_test.py --layer db --shape burst

Layers (one report each):
  full  the real chat backend (mcp_server/chat.py: budgets, number check, answer log) -> our MCP
        server over stdio -> gateway EXECUTE AS each agent -> secure views -> call log. A stub
        model stands in for Claude: fixed tool choices, a fixed "model time" per round (1.5 s, the
        4.2 eval's median question took 2.3 s), no tokens, no API key.
  db    the same tool SQL straight through the Executor: database limits without the server.
  finance  only finance's residual report (with --finance-every), the baseline for the storm
  sql   "agent-written SQL": each agent logged in as its own read-only SQL user sends varied
        ad-hoc queries on the secure views. The PhoenixAI pitch scenario; our assistant never does
        this (ADR 0003: fixed tools only). Labelled as such in every report.
Shapes:
  steady  every agent at the per-agent budget maximum (10 questions a minute, agent.yaml), with a
          random phase, for --minutes after --warmup (warm-up calls are not counted)
  burst   every agent asks one question in the same second
Runs only against the local cluster (127.0.0.1). Passwords are read by this script from .secrets/
and .env, never printed. Results: benchmarks/results/ (git-ignored); summary on stdout.
"""

import argparse
import asyncio
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

AGENTS = [f"agent_{i:04d}" for i in range(1, 301)]
MODEL_SECONDS = 1.5
# Five business questions = the five fixed tools (the customer's own questions, card 4.1).
QUESTIONS = [
    ("What did I earn in November 2026?", [("get_my_earnings", {"month": "2026-11"})]),
    ("Who were my top 5 merchants in November 2026?",
     [("get_my_top_merchants", {"month": "2026-11", "limit": 5})]),
    ("My commission for the last 12 months?",
     [("get_my_earnings_trend", {"from_month": "2025-12", "to_month": "2026-11"})]),
    ("October 2026 by processor, and compared with November?",
     [("get_my_earnings_by_processor", {"month": "2026-10"}),
      ("compare_my_months", {"month_a": "2026-10", "month_b": "2026-11"})]),
    ("How did October and November 2026 compare?",
     [("compare_my_months", {"month_a": "2026-10", "month_b": "2026-11"})]),
]  # fmt: skip
# Agent-written SQL (layer sql): varied filters, joins, groupings on the agent's own views.
AD_HOC = [
    "SELECT SUM(commission_cents) FROM pp_secure.sv_my_earnings WHERE month_start = '{m}'",
    "SELECT month_start, SUM(residual_cents) FROM pp_secure.sv_my_earnings "
    "WHERE month_start BETWEEN '2026-01-01' AND '{m}' GROUP BY 1 ORDER BY 1",
    "SELECT processor_id, SUM(sales_cents), SUM(commission_cents) FROM pp_secure.sv_my_earnings "
    "WHERE month_start = '{m}' GROUP BY 1",
    "SELECT m.merchant_name, SUM(e.commission_cents) c FROM pp_secure.sv_my_earnings e "
    "JOIN pp_secure.sv_my_merchants m ON m.merchant_id = e.merchant_id "
    "WHERE e.month_start = '{m}' GROUP BY 1 ORDER BY c DESC LIMIT {n}",
    "SELECT m.mcc, COUNT(DISTINCT m.merchant_id), SUM(e.sales_cents) "
    "FROM pp_secure.sv_my_earnings e JOIN pp_secure.sv_my_merchants m "
    "ON m.merchant_id = e.merchant_id GROUP BY 1 ORDER BY 3 DESC",
    "SELECT m.state, SUM(e.residual_cents) FROM pp_secure.sv_my_earnings e "
    "JOIN pp_secure.sv_my_merchants m ON m.merchant_id = e.merchant_id "
    "WHERE e.month_start >= '{m}' - INTERVAL 3 MONTH GROUP BY 1",
    "SELECT COUNT(*) FROM pp_secure.sv_my_merchants WHERE status = 'active'",
    "SELECT merchant_id, SUM(txn_count) t FROM pp_secure.sv_my_earnings WHERE month_start = '{m}' "
    "GROUP BY 1 HAVING t > {n} ORDER BY t DESC LIMIT 10",
    "SELECT date_format(month_start, '%Y-%m'), SUM(refunds_cents), SUM(chargebacks_cents) "
    "FROM pp_secure.sv_my_earnings GROUP BY 1 ORDER BY 1 DESC LIMIT 6",
    "SELECT COUNT(*), SUM(amount_cents) FROM pp_secure.sv_my_transactions "
    "WHERE txn_ts >= NOW() - INTERVAL 1 HOUR",
    "SELECT card_brand, COUNT(*) FROM pp_secure.sv_my_transactions "
    "WHERE txn_ts >= '{m}' AND txn_ts < '{m}' + INTERVAL 1 DAY GROUP BY 1",
    "SELECT pricing_plan_id, COUNT(*) FROM pp_secure.sv_my_merchants GROUP BY 1",
]
MONTHS = [f"2026-{m:02d}-01" for m in range(1, 12)]
# Finance's 12-month residual report (success criterion 1), as finance_demo on its secure view.
FINANCE_REPORT = (
    "SELECT date_format(month_start, '%Y-%m') AS month, processor_name,"
    " COUNT(DISTINCT merchant_id), SUM(txn_count), SUM(net_cents), SUM(residual_cents),"
    " SUM(commission_cents) FROM pp_secure.sv_fin_earnings"
    " WHERE month_start >= '2025-12-01' AND month_start < '2026-12-01' GROUP BY 1, 2 ORDER BY 1, 2"
)


# ---------- pure parts (tested in tests/test_load_test.py) ----------


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (p in 0..100)."""
    if not values:
        return None
    v = sorted(values)
    k = max(1, -(-len(v) * p // 100))  # ceil
    return v[int(k) - 1]


def schedule(agents: list[str], per_minute: float, seconds: float, seed: int = 7):
    """(offset seconds, agent) for each question: every agent evenly at `per_minute`, random phase.
    Spaced a little over 60/per_minute so a sliding 60 s window never holds more than per_minute."""
    rng = random.Random(seed)  # noqa: S311 - load timing, not security
    gap = 60.0 / per_minute * 1.01
    out = []
    for a in agents:
        t = rng.uniform(0, gap)
        while t < seconds:
            out.append((t, a))
            t += gap
    return sorted(out)


def burst(agents: list[str]):
    return [(0.0, a) for a in agents]


def summarize(samples: list[float], errors: dict, seconds: float) -> dict:
    n = len(samples) + sum(errors.values())
    return {
        "calls": n,
        "ok": len(samples),
        "errors": dict(errors),
        "per_second": round(n / seconds, 1) if seconds else None,
        "p50_s": _r(percentile(samples, 50)),
        "p95_s": _r(percentile(samples, 95)),
        "p99_s": _r(percentile(samples, 99)),
        "max_s": _r(max(samples) if samples else None),
    }


def _r(x):
    return None if x is None else round(x, 3)


def answer_from(result: dict) -> str:
    """The stub model's answer: copy one display value from the tool rows (passes the number
    check, like a correct model answer), or the no-data sentence."""
    rows = result.get("rows") or []
    if not rows:
        month = next(iter(result.get("arguments", {}).values()), "")
        return f"There is no data for {month}."
    for k, v in rows[0].items():
        if isinstance(v, str) and v.startswith(("$", "-$")):
            return f"Your {k.replace('_', ' ')} is {v}."
    return "Here are your results."


@dataclass
class StubModel:
    """AsyncAnthropic stand-in: a fixed plan per question, MODEL_SECONDS per round, no tokens.
    Records the time from asking for a tool to getting the result (the tool round trip)."""

    model_seconds: float = MODEL_SECONDS
    tool_times: list = field(default_factory=list)  # (asked at, seconds until the result)
    _asked: dict = field(default_factory=dict)

    def __post_init__(self):
        self.messages = self

    @staticmethod
    def _usage():
        return SimpleNamespace(
            input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )  # fmt: skip

    async def create(self, **kw):
        msgs = kw["messages"]
        question = msgs[0]["content"]
        results = [
            json.loads(b["content"])
            for m in msgs
            if m["role"] == "user" and isinstance(m["content"], list)
            for b in m["content"]
        ]
        key = (question, len(results))
        if results and (key[0], len(results) - 1) in self._asked:
            asked = self._asked.pop((key[0], len(results) - 1))
            self.tool_times.append((asked, time.monotonic() - asked))
        await asyncio.sleep(self.model_seconds)
        plan = dict(QUESTIONS)[question.split(" #")[0]]
        if len(results) < len(plan):
            name, args = plan[len(results)]
            self._asked[key] = time.monotonic()
            block = SimpleNamespace(type="tool_use", id=f"t{len(results)}", name=name, input=args)
            return SimpleNamespace(stop_reason="tool_use", content=[block], usage=self._usage())
        text = SimpleNamespace(type="text", text=answer_from(results[-1]))
        return SimpleNamespace(stop_reason="end_turn", content=[text], usage=self._usage())


# ---------- live parts ----------


class CpuSampler(threading.Thread):
    """StarRocks container CPU every 5 s (docker stats)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.samples: list[float] = []
        self.stop = threading.Event()

    def run(self):
        docker = shutil.which("docker")
        while not self.stop.is_set() and docker:
            out = subprocess.run(
                [docker, "stats", "--no-stream", "--format", "{{.CPUPerc}}", "pennyperfect-sr"],
                capture_output=True, text=True,
            ).stdout.strip().rstrip("%")  # fmt: skip
            try:
                self.samples.append(float(out))
            except ValueError:
                pass
            self.stop.wait(5)


def secrets() -> dict[str, str]:
    pw = {}
    for line in (ROOT / ".secrets" / "db_users.env").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            pw[k.removeprefix("PW_")] = v
    return pw


class FinanceSampler(threading.Thread):
    """Times finance's residual report every `every` seconds while the agents run."""

    def __init__(self, every: float):
        super().__init__(daemon=True)
        self.every, self.times, self.errors = every, [], {}
        self.stop = threading.Event()

    def run(self):
        import mysql.connector

        cn = mysql.connector.connect(
            host="127.0.0.1", port=9030, user="finance_demo", password=secrets()["finance_demo"],
            autocommit=True, use_pure=True,
        )  # fmt: skip
        cur = cn.cursor()
        while not self.stop.is_set():
            s = time.monotonic()
            try:
                cur.execute(FINANCE_REPORT)
                cur.fetchall()
                self.times.append(time.monotonic() - s)
            except mysql.connector.Error as e:
                self.errors[str(e.errno)] = self.errors.get(str(e.errno), 0) + 1
            self.stop.wait(self.every)
        cn.close()


async def run_full(plan, warmup: float, model_seconds: float) -> dict:
    from mcp import Client

    from mcp_server.agent import settings
    from mcp_server.chat import Chat, server_params
    from mcp_server.events import KafkaEventLog

    cfg = settings()
    stub = StubModel(model_seconds)
    q_times, errors, outcomes = [], {}, {}
    async with Client(server_params(cfg["budgets"]["tool_calls_per_minute"])) as mcp:
        chat = Chat(mcp, stub, KafkaEventLog(), channel="load", cfg=cfg)
        await chat.start()
        t0 = time.monotonic()

        async def one(offset, agent, i):
            await asyncio.sleep(max(0.0, t0 + offset - time.monotonic()))
            q = QUESTIONS[i % len(QUESTIONS)][0]
            a = await chat.ask(agent, f"{q} #{i}")
            counted = offset >= warmup
            outcomes[a.outcome] = outcomes.get(a.outcome, 0) + 1
            if not counted:
                return
            if a.outcome == "answered":
                q_times.append(a.seconds)
            else:
                errors[a.outcome] = errors.get(a.outcome, 0) + 1

        await asyncio.gather(*(one(o, a, i) for i, (o, a) in enumerate(plan)))
        wall = time.monotonic() - t0 - warmup
    tool = [took for asked, took in stub.tool_times if asked >= t0 + warmup]
    return {
        "tool_round_trip": summarize(tool, {}, wall),
        "question": summarize(q_times, errors, wall),
        "chat_outcomes": outcomes,
    }


def run_db(plan, warmup: float, threads: int) -> dict:
    import concurrent.futures as cf

    from mcp_server.tools import Executor

    ex = Executor()
    calls = [c for _, tools in QUESTIONS for c in tools]
    times, errors = [], {}
    lock = threading.Lock()
    t0 = time.monotonic()

    def one(item):
        i, (offset, agent) = item
        time.sleep(max(0.0, t0 + offset - time.monotonic()))
        s = time.monotonic()
        result, info = ex.run_logged(agent, *calls[i % len(calls)])
        took = time.monotonic() - s
        if offset < warmup:
            return
        with lock:
            if info.status in ("ok", "no_data"):
                times.append(took)
            else:
                errors[info.status] = errors.get(info.status, 0) + 1

    with cf.ThreadPoolExecutor(threads) as pool:
        list(pool.map(one, enumerate(plan)))
    return {"tool_sql": summarize(times, errors, time.monotonic() - t0 - warmup)}


def run_sql(agents: list[str], seconds: float, per_minute: float, stop: threading.Event) -> dict:
    """Agent-written SQL: each agent its own login and session, ad-hoc queries at `per_minute`."""
    import mysql.connector

    pw = secrets()
    times, errors = [], {}
    lock = threading.Lock()
    rng = random.Random(11)  # noqa: S311 - load timing, not security

    def agent_loop(agent):
        try:
            cn = mysql.connector.connect(
                host="127.0.0.1", port=9030, user=agent, password=pw[agent], autocommit=True,
                use_pure=True, connection_timeout=10,
            )  # fmt: skip
        except mysql.connector.Error as e:
            with lock:
                errors[f"login {e.errno}"] = errors.get(f"login {e.errno}", 0) + 1
            return
        cur = cn.cursor()
        cur.execute("SET query_timeout = 15")
        gap = 60.0 / per_minute
        next_t = time.monotonic() + rng.uniform(0, gap)
        end = time.monotonic() + seconds
        while time.monotonic() < end and not stop.is_set():
            time.sleep(max(0.0, next_t - time.monotonic()))
            q = rng.choice(AD_HOC).format(m=rng.choice(MONTHS), n=rng.choice([3, 5, 10, 50]))
            s = time.monotonic()
            try:
                cur.execute(q)
                cur.fetchall()
                with lock:
                    times.append(time.monotonic() - s)
            except mysql.connector.Error as e:
                key = re.sub(r"\d+", "#", str(e.msg))[:60]
                with lock:
                    errors[key] = errors.get(key, 0) + 1
            next_t += gap
        cn.close()

    ts = [threading.Thread(target=agent_loop, args=(a,), daemon=True) for a in agents]
    t0 = time.monotonic()
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return {"agent_written_sql": summarize(times, errors, time.monotonic() - t0)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", choices=["full", "db", "sql", "finance"], default="full")
    ap.add_argument("--shape", choices=["steady", "burst"], default="steady")
    ap.add_argument("--agents", type=int, default=300)
    ap.add_argument("--per-minute", type=float, default=None, help="default: agent.yaml budget")
    ap.add_argument("--minutes", type=float, default=5)
    ap.add_argument("--warmup", type=float, default=60, help="seconds not counted (steady)")
    ap.add_argument("--sql-agents", type=int, default=0, help="also run layer sql for N agents")
    ap.add_argument("--sql-per-minute", type=float, default=10)
    ap.add_argument("--threads", type=int, default=300, help="layer db")
    ap.add_argument("--model-seconds", type=float, default=MODEL_SECONDS)
    ap.add_argument("--finance-every", type=float, default=0, help="finance report every N s")
    ap.add_argument("--label", default="", help="settings being measured, for the report")
    a = ap.parse_args()

    from mcp_server.agent import settings

    agents = AGENTS[: a.agents]
    per_minute = a.per_minute or settings()["budgets"]["questions_per_minute"]
    seconds = a.warmup + a.minutes * 60 if a.shape == "steady" else 0
    warmup = a.warmup if a.shape == "steady" else 0.0
    plan = schedule(agents, per_minute, seconds) if a.shape == "steady" else burst(agents)
    extra = f", +{a.sql_agents} agents writing SQL" if a.sql_agents else ""
    print(f"layer {a.layer}, {a.shape}, {len(agents)} agents, {len(plan)} questions{extra}")

    cpu = CpuSampler()
    cpu.start()
    fin = FinanceSampler(a.finance_every) if a.finance_every else None
    if fin:
        fin.start()
    stop = threading.Event()
    sql_res: dict = {}
    sql_thread = None
    if a.sql_agents or a.layer == "sql":
        n = a.sql_agents or a.agents
        dur = max(seconds, 60) - (warmup if a.layer != "sql" else 0)
        sql_thread = threading.Thread(
            target=lambda: sql_res.update(run_sql(AGENTS[-n:], dur, a.sql_per_minute, stop)),
            daemon=True,
        )
        sql_thread.start()
    t_start = datetime.now(UTC)
    if a.layer == "full":
        res = asyncio.run(run_full(plan, warmup, a.model_seconds))
    elif a.layer == "db":
        res = run_db(plan, warmup, a.threads)
    elif a.layer == "finance":
        time.sleep(a.minutes * 60)
        res = {}
    else:
        res = {}
    if sql_thread:
        sql_thread.join()
        res.update(sql_res)
    cpu.stop.set()
    if fin:
        fin.stop.set()
        fin.join()
        res["finance_report"] = summarize(fin.times, fin.errors, 0)
    res.update(
        layer=a.layer, shape=a.shape, agents=len(agents), per_minute=per_minute,
        minutes=a.minutes if a.shape == "steady" else 0, label=a.label,
        started=t_start.isoformat(timespec="seconds"),
        starrocks_cpu_pct={"median": _r(statistics.median(cpu.samples)) if cpu.samples else None,
                           "max": _r(max(cpu.samples)) if cpu.samples else None},
        hardware="single laptop: Apple M1 Pro, 10 cores, 16 GB (Docker 8 GB); 1 FE + 1 BE",
        data="scaled data: 294M transactions, 5,000 merchants, 300 agents",
    )  # fmt: skip
    out_dir = ROOT / "benchmarks" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{t_start:%Y%m%dT%H%M%SZ}_{a.layer}_{a.shape}.json"
    out.write_text(json.dumps(res, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k not in ("hardware", "data")}, indent=1))
    print(f"written to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
