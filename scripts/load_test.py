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
  dashboard  "Monday 9:00" (card 7.2): every agent opens the agent home dashboard
        (sql/dashboards/agent_home/, 4 tiles, run in parallel like a BI tool) once, at a random
        moment within --open-window seconds, logged in as its own read-only user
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
    tool_errors: list = field(default_factory=list)  # same, for results that are an error
    failed: set = field(default_factory=set)  # questions that got an error from a tool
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
            if "error" in results[-1]:
                self.tool_errors.append((asked, time.monotonic() - asked))
            else:
                self.tool_times.append((asked, time.monotonic() - asked))
        if results and "error" in results[-1]:
            self.failed.add(question)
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

# The measured window (time.monotonic), set by the layer that runs: samplers count only inside it.
WINDOW: dict[str, float] = {}


def in_window(samples: list[tuple[float, float]]) -> list[float]:
    start, end = WINDOW.get("start", 0.0), WINDOW.get("end", float("inf"))
    return [v for t, v in samples if start <= t <= end]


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
                self.samples.append((time.monotonic(), float(out)))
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
    """Times finance's residual report, waiting `every` seconds after each one."""

    def __init__(self, every: float):
        super().__init__(daemon=True)
        self.every, self.times, self.errors = every, [], {}
        self.stop = threading.Event()

    def run(self):
        import mysql.connector

        def connect():
            return mysql.connector.connect(
                host="127.0.0.1", port=9030, user="finance_demo",
                password=secrets()["finance_demo"], autocommit=True, use_pure=True,
            )  # fmt: skip

        cn = connect()
        while not self.stop.is_set():
            s = time.monotonic()
            try:
                cur = cn.cursor()
                cur.execute(FINANCE_REPORT)
                cur.fetchall()
                self.times.append((s, time.monotonic() - s))
            except mysql.connector.Error as e:
                if WINDOW.get("start", 0.0) <= s <= WINDOW.get("end", float("inf")):
                    self.errors[str(e.errno)] = self.errors.get(str(e.errno), 0) + 1
                try:
                    cn.close()
                    cn = connect()
                except mysql.connector.Error:
                    pass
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
        WINDOW["start"] = t0 + warmup

        async def one(offset, agent, i):
            await asyncio.sleep(max(0.0, t0 + offset - time.monotonic()))
            q = f"{QUESTIONS[i % len(QUESTIONS)][0]} #{i}"
            a = await chat.ask(agent, q)
            # A tool error reaches the stub as a result, and its answer passes the number check:
            # count it as an error here, not as answered.
            outcome = "tool_error" if a.outcome == "answered" and q in stub.failed else a.outcome
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if offset < warmup:
                return
            if outcome == "answered":
                q_times.append(a.seconds)
            else:
                errors[outcome] = errors.get(outcome, 0) + 1

        await asyncio.gather(*(one(o, a, i) for i, (o, a) in enumerate(plan)))
        WINDOW["end"] = time.monotonic()
        wall = WINDOW["end"] - WINDOW["start"]
    tool = [took for asked, took in stub.tool_times if asked >= t0 + warmup]
    tool_err = sum(1 for asked, _ in stub.tool_errors if asked >= t0 + warmup)
    return {
        # Calls the chat gave up on (15 s tool timeout) never return: they are counted in
        # question errors, not here.
        "tool_round_trip": summarize(tool, {"error": tool_err} if tool_err else {}, wall),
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
    WINDOW["start"] = t0 + warmup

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
    WINDOW["end"] = time.monotonic()
    return {"tool_sql": summarize(times, errors, WINDOW["end"] - WINDOW["start"])}


def run_sql(agents: list[str], seconds: float, per_minute: float, warmup: float = 0.0) -> dict:
    """Agent-written SQL: each agent its own login and session, ad-hoc queries at `per_minute`,
    for `seconds`; queries started in the first `warmup` seconds are not counted."""
    import mysql.connector

    pw = secrets()
    times, errors = [], {}
    lock = threading.Lock()
    t0 = time.monotonic()

    def agent_loop(agent):
        rng = random.Random(agent)  # noqa: S311 - load timing, not security; repeatable per agent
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
        try:
            cur.execute("SET query_timeout = 15")
        except mysql.connector.Error as e:
            with lock:
                errors[f"session {e.errno}"] = errors.get(f"session {e.errno}", 0) + 1
            cn.close()
            return
        gap = 60.0 / per_minute
        next_t = t0 + rng.uniform(0, gap)
        end = t0 + seconds
        while time.monotonic() < end:
            time.sleep(max(0.0, next_t - time.monotonic()))
            q = rng.choice(AD_HOC).format(m=rng.choice(MONTHS), n=rng.choice([3, 5, 10, 50]))
            s = time.monotonic()
            counted = s >= t0 + warmup
            try:
                cur.execute(q)
                cur.fetchall()
                if counted:
                    with lock:
                        times.append(time.monotonic() - s)
            except mysql.connector.Error as e:
                key = re.sub(r"\d+", "#", str(e.msg))[:60]
                if counted:
                    with lock:
                        errors[key] = errors.get(key, 0) + 1
            next_t += gap
        cn.close()

    ts = [threading.Thread(target=agent_loop, args=(a,), daemon=True) for a in agents]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return {
        "agent_written_sql": summarize(times, errors, max(1.0, seconds - warmup)),
        "agent_written_sql_note": "pitch scenario, not our design (ADR 0003: fixed tools only)",
    }


def dashboard_tiles() -> dict[str, str]:
    """name -> SQL of the agent home dashboard tiles (comments removed)."""
    tiles = {}
    for f in sorted((ROOT / "sql" / "dashboards" / "agent_home").glob("*.sql")):
        lines = [x for x in f.read_text().splitlines() if not x.lstrip().startswith("--")]
        sql = "\n".join(lines)
        tiles[f.stem] = sql.strip().rstrip(";")
    return tiles


def run_dashboard(agents: list[str], window: float, seed: int = 7) -> dict:
    """Each agent opens the dashboard once at a random moment in [0, window): all tiles at once,
    one connection per tile (the agent's own login). Per-tile and whole-dashboard times."""
    import concurrent.futures as cf

    import mysql.connector

    pw, tiles = secrets(), dashboard_tiles()
    rng = random.Random(seed)  # noqa: S311 - load timing, not security
    opens = sorted((rng.uniform(0, window), a) for a in agents)
    per_tile: dict[str, list[float]] = {t: [] for t in tiles}
    errors: dict[str, int] = {}
    whole: list[float] = []
    lock = threading.Lock()
    t0 = time.monotonic()
    WINDOW["start"] = t0

    def tile(agent: str, name: str) -> bool:
        s = time.monotonic()
        try:
            cn = mysql.connector.connect(
                host="127.0.0.1", port=9030, user=agent, password=pw[agent], autocommit=True,
                use_pure=True, connection_timeout=10,
            )  # fmt: skip
            try:
                cur = cn.cursor()
                cur.execute(tiles[name])
                cur.fetchall()
            finally:
                cn.close()
        except mysql.connector.Error as e:
            key = f"{name}: " + re.sub(r"\d+", "#", str(e.msg))[:60]
            with lock:
                errors[key] = errors.get(key, 0) + 1
            return False
        with lock:
            per_tile[name].append(time.monotonic() - s)
        return True

    def open_dashboard(item):
        at, agent = item
        time.sleep(max(0.0, t0 + at - time.monotonic()))
        s = time.monotonic()
        with cf.ThreadPoolExecutor(len(tiles)) as pool:
            ok = all(pool.map(lambda n: tile(agent, n), tiles))
        if ok:
            with lock:
                whole.append(time.monotonic() - s)

    with cf.ThreadPoolExecutor(len(agents)) as pool:
        list(pool.map(open_dashboard, opens))
    WINDOW["end"] = time.monotonic()
    wall = WINDOW["end"] - t0
    failed = len(agents) - len(whole)
    return {
        "dashboard": summarize(whole, {"failed dashboards": failed} if failed else {}, wall),
        "tiles": {name: summarize(ts, {}, wall) for name, ts in per_tile.items()},
        "tile_errors": errors,
    }


def cluster_settings() -> dict:
    """The settings being measured, read from the cluster at the start of the run (a label typed
    by hand once said "queue on" while it was off)."""
    from mcp_server.agent import settings
    from mcp_server.tools import PIPELINE_DOP

    def sql(q: str) -> dict:
        out = subprocess.run(  # noqa: S603 - fixed query, our own script
            [str(ROOT / "scripts" / "sr_sql.sh"), "-B", "-N", "-e", q],
            capture_output=True, text=True, timeout=30,
        ).stdout  # fmt: skip
        return dict(line.split("\t")[0:2] for line in out.splitlines() if "\t" in line)

    v = sql("SHOW GLOBAL VARIABLES LIKE '%query_queue%'")
    fe = {}
    for line in subprocess.run(  # noqa: S603
        [str(ROOT / "scripts" / "sr_sql.sh"), "-B", "-N", "-e",
         "ADMIN SHOW FRONTEND CONFIG LIKE '%query_queue_v2%'"],
        capture_output=True, text=True, timeout=30,
    ).stdout.splitlines():  # fmt: skip
        parts = line.split("\t")
        if len(parts) > 2:
            fe[parts[0]] = parts[2]
    rg = subprocess.run(  # noqa: S603
        [str(ROOT / "scripts" / "sr_sql.sh"), "-B", "-e", "SHOW RESOURCE GROUP rg_agents\\G"],
        capture_output=True, text=True, timeout=30,
    ).stdout  # fmt: skip
    return {
        "enable_query_queue_select": v.get("enable_query_queue_select"),
        "enable_group_level_query_queue": v.get("enable_group_level_query_queue"),
        "query_queue_pending_timeout_second": v.get("query_queue_pending_timeout_second"),
        "enable_query_queue_v2": fe.get("enable_query_queue_v2"),
        "query_queue_v2_concurrency_level": fe.get("query_queue_v2_concurrency_level"),
        "rg_agents_classifier_on": "role=pp_agent" in rg,
        "pipeline_dop_tool_queries": PIPELINE_DOP,
        "max_parallel_tool_calls": settings()["capacity"]["max_parallel_tool_calls"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    layers = ["full", "db", "sql", "finance", "dashboard"]
    ap.add_argument("--layer", choices=layers, default="full")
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
    ap.add_argument("--open-window", type=float, default=60, help="layer dashboard: seconds")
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

    run_settings = cluster_settings()
    print(f"settings: {json.dumps(run_settings)}")
    cpu = CpuSampler()
    cpu.start()
    fin = FinanceSampler(a.finance_every) if a.finance_every else None
    if fin:
        fin.start()
    sql_res: dict = {}
    sql_thread = None
    if a.sql_agents or a.layer == "sql":
        n = a.sql_agents or a.agents
        dur = max(seconds, 60)  # the whole run; the warm-up is not counted
        sql_thread = threading.Thread(
            target=lambda: sql_res.update(run_sql(AGENTS[-n:], dur, a.sql_per_minute, warmup)),
            daemon=True,
        )
        sql_thread.start()
    t_start = datetime.now(UTC)
    if a.layer == "full":
        res = asyncio.run(run_full(plan, warmup, a.model_seconds))
    elif a.layer == "db":
        res = run_db(plan, warmup, a.threads)
    elif a.layer == "dashboard":
        res = run_dashboard(agents, a.open_window)
    elif a.layer == "finance":
        WINDOW["start"] = time.monotonic()
        time.sleep(a.minutes * 60)
        WINDOW["end"] = time.monotonic()
        res = {}
    else:
        WINDOW["start"] = time.monotonic() + warmup
        res = {}
    if sql_thread:
        sql_thread.join()
        WINDOW.setdefault("end", time.monotonic())
        res.update(sql_res)
    cpu.stop.set()
    if fin:
        fin.stop.set()
        fin.join()
        res["finance_report"] = summarize(in_window(fin.times), fin.errors, 0)
    cpu_pct = in_window(cpu.samples)
    res.update(
        layer=a.layer, shape=a.shape, agents=len(agents), per_minute=per_minute,
        minutes=a.minutes if a.shape == "steady" else 0, label=a.label, settings=run_settings,
        started=t_start.isoformat(timespec="seconds"),
        ended=datetime.now(UTC).isoformat(timespec="seconds"),
        starrocks_cpu_pct={"median": _r(statistics.median(cpu_pct)) if cpu_pct else None,
                           "max": _r(max(cpu_pct)) if cpu_pct else None},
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
