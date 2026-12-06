#!/usr/bin/env python3
"""Re-check saved eval answers with today's number check, without the Claude API (card 4.2).

    uv run python scripts/recheck_number_check.py evals/results/*.json      (make recheck-numbers)

For every PASSING answer in the given eval result files: re-run its tool calls on the cluster as
its agent (direct Executor; read-only, no API cost), then apply the same rule as the chat backend
(clean the text, number check, refusal trimming). A correct answer that would now be blocked is a
false block. Use it before a paid eval run whenever number_check.py changes.
The result files are local (evals/results/ is git-ignored); exit 1 if any answer is blocked.
"""

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp_server.chat import REFUSAL_PREFIX  # noqa: E402
from mcp_server.number_check import check, clean  # noqa: E402
from mcp_server.tools import Executor, claude_tools  # noqa: E402


def main(paths: list[str]) -> int:
    questions = yaml.safe_load((ROOT / "evals" / "questions.yaml").read_text())["questions"]
    by_id = {q["id"]: q for q in questions}
    ex = Executor()
    specs = claude_tools(ex.tools)
    facts = " ".join(
        [t["description"] for t in specs]
        + [
            p.get("description", "")
            for t in specs
            for p in t["input_schema"]["properties"].values()
        ]
    )
    cache: dict = {}
    total = blocked = trimmed = 0
    for path in paths:
        for run in json.loads(Path(path).read_text())["runs"]:
            if not run.get("pass") or not run.get("answer") or run["id"] not in by_id:
                continue
            q = by_id[run["id"]]
            results = []
            for t in run.get("tools", []):
                key = (q["agent"], t["name"], json.dumps(t["input"], sort_keys=True))
                if key not in cache:
                    cache[key] = ex.run(q["agent"], t["name"], t["input"])
                results.append(cache[key])
            text = clean(run.get("model_text") or run["answer"])
            total += 1
            c = check(text, q["text"], results, facts)
            if c.ok:
                continue
            refusal = text.replace("’", "'").lower().startswith(REFUSAL_PREFIX)
            if refusal and not any(r.get("rows") for r in results):
                trimmed += 1
                print(f"trimmed {run['id']}: {list(c.failed)}")
            else:
                blocked += 1
                print(f"BLOCKED {run['id']}: {list(c.failed)} in {text[:160]!r}")
    print(
        f"{total} passing answers re-checked, {blocked} blocked, {trimmed} refusals trimmed, "
        f"{len(cache)} tool calls re-run"
    )
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
