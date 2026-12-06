"""Run the AI agent's eval against the live cluster and the Claude API (cards 4.1, 4.2).

    uv run python -m evals.run_eval                       the chosen model (mcp_server/agent.yaml)
    uv run python -m evals.run_eval --sweep               Haiku 5.5 at low, medium, high effort
    uv run python -m evals.run_eval --model claude-sonnet-5-5 --effort medium --only q05,r07

End to end, the way a sales agent is answered (card 4.2): the chat backend, our MCP server over
stdio, the number check and the call log (channel "eval"). Code grades the answer the agent SAW
(evals/grading.py). Needs make up and make ai-log-start. The per-agent rate limits are raised for
the eval only (it asks ~60 questions as one agent in minutes); budgets per question are not.
Each question runs k times (default 3) as its agent. The bar: pass^k = 100% (every run of every
question) and 0 number-check blocks. Reports outcomes, cost, latency and tokens, and writes the full
runs to evals/results/ (git-ignored). Stops starting new runs once --max-cost is spent.
The API key is read from ANTHROPIC_API_KEY or .env, never printed.
Exit 0 only if the last configuration run scored pass^k = 100% with no number-check block.
"""

import argparse
import asyncio
import json
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import yaml

from evals.grading import expected_values, grade, passed
from evals.truth import load_truth
from mcp_server.agent import PRICES, USAGE_KEYS, api_cost, settings
from mcp_server.chat import open_chat

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evals" / "results"
SWEEP = [("claude-haiku-5-5", "low"), ("claude-haiku-5-5", "medium"), ("claude-haiku-5-5", "high")]
EVAL_LIMITS = {
    "questions_per_minute": 10**6,
    "questions_per_day": 10**6,
    "tool_calls_per_minute": 10**6,
}


def cost(model: str, usage: dict) -> float:
    """For the printed summary only; the logged cost is the Decimal from api_cost."""
    return float(api_cost(model, usage))


async def run_config(questions, truth, model, effort, k, workers, budget) -> dict:
    cfg = settings()
    cfg["budgets"] = dict(cfg["budgets"], **EVAL_LIMITS)
    expected = {q["id"]: expected_values(q, truth) for q in questions}
    jobs = [(q, trial) for trial in range(k) for q in questions]
    spent = {"usd": 0.0, "skipped": 0}
    gate = asyncio.Semaphore(workers)

    async def one(chat, job):
        q, trial = job
        async with gate:
            if spent["usd"] >= budget["left"]:
                spent["skipped"] += 1
                return None
            try:
                a = await chat.ask(q["agent"], q["text"])
                outcome, reason = grade(q, a.text, a.stop_reason, a.tool_calls, expected[q["id"]])
                run = {
                    "id": q["id"],
                    "trial": trial,
                    "outcome": outcome,
                    "reason": reason,
                    "pass": passed(q, outcome) and a.outcome != "fallback",
                    "answer": a.text,
                    "chat_outcome": a.outcome,
                    "number_check": None if a.number_check is None else list(a.number_check.failed),
                    "model_text": a.model_text,
                    "question_id": a.question_id,
                    "stop_reason": a.stop_reason,
                    "refusal_category": a.refusal_category,
                    "tools": [{"name": c["name"], "input": c["input"]} for c in a.tool_calls],
                    "usage": a.usage,
                    "api_calls": a.api_calls,
                    "seconds": round(a.seconds, 2),
                    "cost_usd": float(a.cost_usd),
                }
            except anthropic.APIError as e:
                run = {
                    "id": q["id"],
                    "trial": trial,
                    "outcome": "error",
                    "pass": False,
                    "reason": f"API error {type(e).__name__}",
                    "chat_outcome": "error",
                    "usage": None,
                    "cost_usd": 0.0,
                    "seconds": 0.0,
                    "api_calls": 0,
                }
            spent["usd"] += run["cost_usd"]
            print("." if run["pass"] else "x", end="", flush=True)
            return run

    async with open_chat("eval", model, effort, cfg=cfg) as chat:
        runs = [r for r in await asyncio.gather(*(one(chat, j) for j in jobs)) if r is not None]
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
    tokens = {key: sum((r["usage"] or {}).get(key, 0) for r in runs) for key in USAGE_KEYS}
    return {
        "model": model,
        "effort": effort,
        "k": k,
        "path": "chat backend -> MCP server (stdio) -> number check -> call log",
        "questions": len(questions),
        "questions_complete": len(complete),
        "pass_k": pass_k,
        "pass_k_pct": round(100 * pass_k / len(questions), 1),
        "pass_1_pct": round(100 * sum(r["pass"] for r in runs) / max(1, len(runs)), 1),
        "outcomes": outcomes,
        "number_check_blocks": sum(r.get("chat_outcome") == "fallback" for r in runs),
        "refusals_trimmed": sum(r.get("chat_outcome") == "refusal_trimmed" for r in runs),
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
    print(
        f"  number-check blocks: {res['number_check_blocks']}, "
        f"refusals trimmed to the refusal phrase: {res['refusals_trimmed']}"
    )
    if res["runs_skipped_for_budget"]:
        print(f"  {res['runs_skipped_for_budget']} runs skipped: budget spent")
    for r in res["runs"]:
        if not r["pass"]:
            print(
                f"  FAIL {r['id']}#{r['trial']} {r['outcome']}: {r['reason']}"
                f" | {(r.get('answer') or '')[:140]!r}"
            )
            if r.get("chat_outcome") == "fallback":
                print(f"    blocked {r['number_check']} in {(r.get('model_text') or '')[:160]!r}")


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
    RESULTS.mkdir(parents=True, exist_ok=True)
    budget = {"left": a.max_cost}
    last = None
    for model, effort in configs:
        if model not in PRICES:
            sys.exit(f"no price for {model} in mcp_server/agent.py")
        print(f"{model} effort={effort}: {len(questions)} questions x k={a.k}, through MCP")
        last = asyncio.run(run_config(questions, truth, model, effort, a.k, a.workers, budget))
        print_summary(last)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        out = RESULTS / f"{stamp}_{model}_{effort}.json"
        out.write_text(json.dumps(last, indent=1, default=str))
        print(f"  runs written to {out.relative_to(ROOT)}")
        if budget["left"] <= 0:
            print("budget spent: stopping")
            break
    ok = last and last["pass_k"] == len(questions) and last["number_check_blocks"] == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
