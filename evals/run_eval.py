"""Run the AI agent's eval against the live cluster and the Claude API (card 4.1).

    uv run python -m evals.run_eval                       the chosen model (mcp_server/agent.yaml)
    uv run python -m evals.run_eval --sweep               Haiku 5.5 at low, medium, high effort
    uv run python -m evals.run_eval --model claude-sonnet-5-5 --effort medium --only q05,r07

Each question runs k times (default 3) as its agent; code grades every run (evals/grading.py).
The bar: pass^k = 100% (every run of every question). Reports outcomes, cost, latency and tokens,
and writes the full runs to evals/results/ (git-ignored). Stops starting new runs once --max-cost
is spent. The API key is read from ANTHROPIC_API_KEY or .env, never printed.
Exit 0 only if the last configuration run scored pass^k = 100%.
"""

import argparse
import json
import os
import statistics
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import yaml

from evals.grading import expected_values, grade, passed
from evals.truth import load_truth
from mcp_server.agent import answer, settings
from mcp_server.tools import Executor

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evals" / "results"

# $ per million tokens (Claude pricing, checked Dec 6, 2026). Cache write = 5-minute TTL.
PRICES = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
}
SWEEP = [("claude-haiku-5-5", "low"), ("claude-haiku-5-5", "medium"), ("claude-haiku-5-5", "high")]


def api_key() -> str:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("ANTHROPIC_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"')
    sys.exit("ANTHROPIC_API_KEY not set and not in .env")


def cost(model: str, usage: dict) -> float:
    p = PRICES[model]
    return (
        usage["input_tokens"] * p["input"]
        + usage["output_tokens"] * p["output"]
        + usage["cache_creation_input_tokens"] * p["cache_write"]
        + usage["cache_read_input_tokens"] * p["cache_read"]
    ) / 1_000_000


def run_config(client, executor, questions, truth, model, effort, k, workers, budget) -> dict:
    s = settings()
    expected = {q["id"]: expected_values(q, truth) for q in questions}
    jobs = [(q, trial) for trial in range(k) for q in questions]
    lock = threading.Lock()
    spent = {"usd": 0.0, "skipped": 0}

    def one(job):
        q, trial = job
        with lock:
            if spent["usd"] >= budget["left"]:
                spent["skipped"] += 1
                return None
        try:
            a = answer(
                client,
                executor,
                q["agent"],
                q["text"],
                model,
                effort,
                s["max_tool_rounds"],
                s["max_tokens"],
            )
            outcome, reason = grade(q, a.text, a.stop_reason, a.tool_calls, expected[q["id"]])
            run = {
                "id": q["id"],
                "trial": trial,
                "outcome": outcome,
                "reason": reason,
                "pass": passed(q, outcome),
                "answer": a.text,
                "stop_reason": a.stop_reason,
                "refusal_category": a.refusal_category,
                "tools": [{"name": c["name"], "input": c["input"]} for c in a.tool_calls],
                "usage": a.usage,
                "api_calls": a.api_calls,
                "seconds": round(a.seconds, 2),
                "cost_usd": cost(model, a.usage),
            }
        except anthropic.APIError as e:
            run = {
                "id": q["id"],
                "trial": trial,
                "outcome": "error",
                "pass": False,
                "reason": f"API error {type(e).__name__}",
                "usage": None,
                "cost_usd": 0.0,
                "seconds": 0.0,
                "api_calls": 0,
            }
        with lock:
            spent["usd"] += run["cost_usd"]
        mark = "." if run["pass"] else "x"
        print(mark, end="", flush=True)
        return run

    with ThreadPoolExecutor(max_workers=workers) as pool:
        runs = [r for r in pool.map(one, jobs) if r is not None]
    print()
    budget["left"] -= spent["usd"]

    by_q: dict = {}
    for r in runs:
        by_q.setdefault(r["id"], []).append(r)
    complete = {qid: rs for qid, rs in by_q.items() if len(rs) == k}
    pass_k = sum(all(r["pass"] for r in rs) for rs in complete.values())
    outcomes: dict = {}
    for r in runs:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    secs = sorted(r["seconds"] for r in runs if r["seconds"])
    tokens = {
        key: sum((r["usage"] or {}).get(key, 0) for r in runs)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    }
    return {
        "model": model,
        "effort": effort,
        "k": k,
        "questions": len(questions),
        "questions_complete": len(complete),
        "pass_k": pass_k,
        "pass_k_pct": round(100 * pass_k / len(questions), 1),
        "pass_1_pct": round(100 * sum(r["pass"] for r in runs) / max(1, len(runs)), 1),
        "outcomes": outcomes,
        "runs_skipped_for_budget": spent["skipped"],
        "cost_usd": round(spent["usd"], 4),
        "cost_per_question_usd": round(spent["usd"] / max(1, len(runs)), 5),
        "latency_p50_s": round(statistics.median(secs), 2) if secs else None,
        "latency_p95_s": round(secs[int(0.95 * (len(secs) - 1))], 2) if secs else None,
        "tokens": tokens,
        "failed": sorted({r["id"] for r in runs if not r["pass"]}),
        "runs": runs,
    }


def print_summary(res: dict) -> None:
    print(
        f"\n{res['model']} effort={res['effort']}: "
        f"pass^{res['k']} {res['pass_k']}/{res['questions']}"
        f" ({res['pass_k_pct']}%), pass@1 {res['pass_1_pct']}%, cost ${res['cost_usd']:.4f}"
        f" (${res['cost_per_question_usd']:.5f}/question), p50 {res['latency_p50_s']} s,"
        f" p95 {res['latency_p95_s']} s"
    )
    print(f"  outcomes {res['outcomes']}  tokens {res['tokens']}")
    if res["runs_skipped_for_budget"]:
        print(f"  {res['runs_skipped_for_budget']} runs skipped: budget spent")
    for r in res["runs"]:
        if not r["pass"]:
            print(
                f"  FAIL {r['id']}#{r['trial']} {r['outcome']}: {r['reason']}"
                f" | {(r.get('answer') or '')[:140]!r}"
            )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--only", help="comma-separated question ids")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-cost", type=float, default=1.00, help="US dollars for the whole command")
    a = ap.parse_args()

    s = settings()
    configs = SWEEP if a.sweep else [(a.model or s["model"], a.effort or s["effort"])]
    questions = yaml.safe_load((ROOT / "evals" / "questions.yaml").read_text())["questions"]
    if a.only:
        wanted = set(a.only.split(","))
        questions = [q for q in questions if q["id"] in wanted]
    truth = load_truth()
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    executor = Executor()
    RESULTS.mkdir(parents=True, exist_ok=True)
    budget = {"left": a.max_cost}
    last = None
    for model, effort in configs:
        print(f"{model} effort={effort}: {len(questions)} questions x k={a.k}")
        last = run_config(client, executor, questions, truth, model, effort, a.k, a.workers, budget)
        print_summary(last)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        out = RESULTS / f"{stamp}_{model}_{effort}.json"
        out.write_text(json.dumps(last, indent=1, default=str))
        print(f"  runs written to {out.relative_to(ROOT)}")
        if budget["left"] <= 0:
            print("budget spent: stopping")
            break
    return 0 if last and last["pass_k"] == len(questions) else 1


if __name__ == "__main__":
    sys.exit(main())
