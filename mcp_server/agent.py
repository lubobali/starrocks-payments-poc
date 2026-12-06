"""One question from one sales agent, answered with the fixed tools (card 4.1).

The loop is small on purpose: Claude picks tools, our Executor runs them as the asking agent, and
Claude writes the answer from the results. Card 4.2 wraps the same tools in the MCP server and adds
the number check and the call log around this loop.

API choices (Claude docs, checked Dec 6, 2026): tool_choice auto (forced tool use is rejected on
Sonnet 5.5 and later), strict tool schemas, effort set explicitly in output_config (defaults
differ by model), no temperature (removed), no prefill (rejected), the system prompt and tool list
cached, the whole assistant content (thinking included) sent back each round, and
stop_reason "refusal" reported as its own outcome. No refusal fallback to another model: the
eval must score the model we chose.
"""

import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from mcp_server.tools import Executor, claude_tools, result_json

HERE = Path(__file__).resolve().parent


def settings() -> dict:
    return yaml.safe_load((HERE / "agent.yaml").read_text())


def system_prompt() -> list[dict]:
    text = (HERE / "system_prompt.md").read_text() + "\n" + (HERE / "glossary.md").read_text()
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


@dataclass
class Answer:
    text: str = ""
    stop_reason: str = ""
    refusal_category: str | None = None
    tool_calls: list[dict] = field(default_factory=list)  # name, input, result
    usage: dict = field(
        default_factory=lambda: dict.fromkeys(
            (
                "input_tokens",
                "output_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
            ),
            0,
        )
    )
    api_calls: int = 0
    seconds: float = 0.0


def answer(
    client,
    executor: Executor,
    agent_user: str,
    question: str,
    model: str,
    effort: str,
    max_tool_rounds: int = 5,
    max_tokens: int = 4000,
) -> Answer:
    t0 = time.time()
    out = Answer()
    system, tools = system_prompt(), claude_tools(executor.tools)
    messages: list = [{"role": "user", "content": question}]
    for round_no in range(max_tool_rounds + 1):
        resp = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            tools=tools,
            tool_choice={"type": "auto"},
            output_config={"effort": effort},
            messages=messages,
        )
        out.api_calls += 1
        for k in out.usage:
            out.usage[k] += getattr(resp.usage, k, 0) or 0
        out.stop_reason = resp.stop_reason
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            out.refusal_category = getattr(details, "category", None)
            break
        if resp.stop_reason == "tool_use":
            if round_no == max_tool_rounds:
                out.stop_reason = "tool_round_limit"
                break
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                result = executor.run(agent_user, block.name, block.input)
                out.tool_calls.append({"name": block.name, "input": block.input, "result": result})
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result_json(result),
                        "is_error": "error" in result,
                    }
                )
            messages.append({"role": "user", "content": results})  # all results in one message
            continue
        out.text = "".join(b.text for b in resp.content if b.type == "text").strip()
        break
    out.seconds = time.time() - t0
    return out
