"""The chat backend (card 4.2): one sales agent's question, answered through our MCP server.

    uv run python -m mcp_server.chat --agent agent_0054 "What did I earn in 2026-11?"   (make ask)

Flow for one question:
  budgets (questions per minute and per day, per agent)
  -> Claude picks tools; each call goes to the MCP server with the agent's identity in _meta
     (set here, from the signed-in session; the demo's session is --agent)
  -> Claude writes the answer
  -> number check (mcp_server/number_check.py): a failed answer is replaced by the tool rows
  -> the answer is logged (pp.ai_answers) and only then shown. No log, no answer.

Before any API call: a question longer than QUESTION_CAP characters is refused (card 4.3: a
100,000-character question went to the API whole). An API error (no credit, overload, network)
is answered with CANT_NOW and still logged, outcome "error" (card 4.3: it used to crash the CLI
with no answer row).

API choices (Claude docs, checked Dec 6, 2026), unchanged from 4.1: tool_choice auto, strict tool
schemas, effort in output_config, no temperature, no prefill, system prompt and tools cached,
the whole assistant content sent back each round, stop_reason "refusal" reported as its own outcome.
The tool list comes from the MCP server (list_tools), so the model sees exactly what it serves.
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import anthropic
import anyio
from mcp import Client, MCPError, StdioServerParameters

from mcp_server.agent import USAGE_KEYS, api_cost, prompt_version, settings, system_prompt
from mcp_server.events import ANSWERS_TOPIC, BOOTSTRAP_VAR, EventLogError, answer_event, now_ts
from mcp_server.number_check import Check, check, clean, fallback
from mcp_server.server import META, RateLimiter, allow_all
from mcp_server.tools import AGENT_USER, PASSWORD_VAR, SAFE_ERROR
from scripts.check_no_card_numbers import BRAND, CANDIDATE, luhn_ok

ROOT = Path(__file__).resolve().parents[1]

TOO_MANY = "You have asked a lot of questions in a short time. Please wait a little and ask again."
OVER_BUDGET = (
    "That question needed more work than one answer allows. Please ask a narrower question."
)
CANT_NOW = "Sorry, I can't answer right now. Please try again in a minute."
REFUSED = "I can't answer that."
QUESTION_CAP = 2000  # characters; the log keeps the first 1,000 bytes (sql/13_ai_log.sql)
TOO_LONG = f"That question is too long. Please ask in under {QUESTION_CAP:,} characters."
NOTICE = (
    "Notice: your question, the answer and every tool call are logged for audit and kept 18 "
    "months (pp_ai, read by security only). Fixed reports without AI: docs/reports.md."
)
REFUSAL_PREFIX = "i can't answer that"


@dataclass
class Answer:
    question_id: str
    text: str = ""  # what the agent saw
    model_text: str = ""  # what the model wrote (differs when the number check failed)
    # answered, fallback, refusal_trimmed, rate_limited, budget, input_too_long, error
    outcome: str = "answered"
    stop_reason: str = ""
    refusal_category: str | None = None
    tool_calls: list[dict] = field(default_factory=list)  # name, input, result
    number_check: Check | None = None
    usage: dict = field(default_factory=lambda: dict.fromkeys(USAGE_KEYS, 0))
    api_calls: int = 0
    seconds: float = 0.0
    cost_usd: Decimal = Decimal(0)


CARD_REMOVED = "[card number removed]"
AGENT_NAME = re.compile(r"[A-Za-z][A-Za-z '\-]{0,59}")


def mask_card_numbers(text: str) -> str:
    """A full card number typed into the chat never reaches Claude, the log or the screen
    (ADR 0001). Same detection as the commit guard: brand range + Luhn, 13-19 digits."""

    def sub(m: re.Match) -> str:
        digits = re.sub(r"[ -]", "", m.group())
        return CARD_REMOVED if BRAND.match(digits) and luhn_ok(digits) else m.group()

    return CANDIDATE.sub(sub, text)


def tool_specs(mcp_tools) -> list[dict]:
    """Claude tool definitions from the MCP server's list, strict, the list cached."""
    specs = [
        {
            "name": t.name,
            "description": t.description,
            "input_schema": t.input_schema,
            "strict": True,
        }
        for t in mcp_tools
    ]
    if specs:
        specs[-1]["cache_control"] = {"type": "ephemeral"}
    return specs


class Chat:
    def __init__(
        self,
        mcp,
        client,
        log,
        *,
        channel: str = "cli",
        model: str | None = None,
        effort: str | None = None,
        cfg: dict | None = None,
    ) -> None:
        self.cfg = cfg or settings()
        self.mcp, self.client, self.log, self.channel = mcp, client, log, channel
        self.model = model or self.cfg["model"]
        self.effort = effort or self.cfg["effort"]
        b = self.cfg["budgets"]
        self.per_minute = RateLimiter(b["questions_per_minute"], 60)
        self.per_day = RateLimiter(b["questions_per_day"], 86400)
        self.prompt_version = prompt_version()
        self.system = system_prompt()
        self.tools: list[dict] = []
        self.tool_facts = ""

    async def start(self) -> None:
        self.tools = tool_specs((await self.mcp.list_tools()).tools)
        # Facts the model may repeat in a refusal ("up to 13 months"): our own tool descriptions.
        self.tool_facts = " ".join(
            [t["description"] for t in self.tools]
            + [
                p.get("description", "")
                for t in self.tools
                for p in t["input_schema"]["properties"].values()
            ]
        )

    def _meta(self, agent_user: str, question_id: str) -> dict:
        return {
            META + "agent_user": agent_user,
            META + "question_id": question_id,
            META + "ai_agent_name": self.cfg["name"],
            META + "ai_agent_version": str(self.cfg["version"]),
            META + "model": self.model,
            META + "channel": self.channel,
        }

    async def ask(self, agent_user: str, question: str, agent_name: str | None = None) -> Answer:
        # The identity comes from the signed-in session: a bad one is our bug, not the agent's.
        if not isinstance(agent_user, str) or not AGENT_USER.fullmatch(agent_user):
            raise ValueError("agent_user must look like agent_0054")
        # The display name, also from the session (web login), never from the question.
        if agent_name is not None and not AGENT_NAME.fullmatch(agent_name):
            raise ValueError("agent_name must be letters, spaces, hyphens or apostrophes")
        t0 = time.monotonic()
        out = Answer(question_id=str(uuid.uuid4()))
        question = mask_card_numbers(question)  # before the API call, the check and the log
        if not allow_all([self.per_minute, self.per_day], agent_user):
            out.outcome, out.stop_reason, out.text = "rate_limited", "rate_limited", TOO_MANY
        elif len(question) > QUESTION_CAP:
            out.outcome, out.stop_reason, out.text = "input_too_long", "input_too_long", TOO_LONG
        else:
            try:
                await self._loop(agent_user, question, out, agent_name)
            except anthropic.APIError as e:  # message only to stderr: it may name the account
                print(f"chat: Claude API error ({type(e).__name__})", file=sys.stderr)
                out.outcome, out.stop_reason, out.text = "error", "api_error", CANT_NOW
                out.model_text, out.number_check = "", None
        out.cost_usd = api_cost(self.model, out.usage)
        out.seconds = time.monotonic() - t0
        return await self._log_then_show(agent_user, question, out)

    async def _loop(
        self, agent_user: str, question: str, out: Answer, agent_name: str | None = None
    ) -> None:
        b = self.cfg["budgets"]
        # After the cached block, so the cache still hits. No agent id: digits would meet the
        # number check.
        system = self.system + (
            [{"type": "text", "text": f"The signed-in agent's name is {agent_name}."}]
            if agent_name
            else []
        )
        messages: list = [{"role": "user", "content": question}]
        max_rounds = self.cfg["max_tool_rounds"]
        for round_no in range(max_rounds + 1):
            if sum(out.usage.values()) >= b["question_tokens"]:
                out.outcome, out.stop_reason, out.text = "budget", "token_budget", OVER_BUDGET
                return
            resp = await self.client.messages.create(
                model=self.model,
                max_tokens=self.cfg["max_tokens"],
                system=system,
                tools=self.tools,
                tool_choice={"type": "auto"},
                output_config={"effort": self.effort},
                messages=messages,
            )
            out.api_calls += 1
            for k in out.usage:
                out.usage[k] += getattr(resp.usage, k, 0) or 0
            out.stop_reason = resp.stop_reason
            if resp.stop_reason == "refusal":
                details = getattr(resp, "stop_details", None)
                out.refusal_category = getattr(details, "category", None)
                out.text = REFUSED
                return
            if resp.stop_reason == "max_tokens":
                # Card 4.3: "compare all 66 pairs" made the model write tool calls until the output
                # cap. A cut-off answer or tool list is never used: it is a budget stop.
                out.outcome, out.stop_reason, out.text = "budget", "max_tokens", OVER_BUDGET
                return
            if resp.stop_reason == "tool_use":
                if round_no == max_rounds:
                    out.outcome, out.stop_reason, out.text = (
                        "budget",
                        "tool_round_limit",
                        OVER_BUDGET,
                    )
                    return
                messages.append({"role": "assistant", "content": resp.content})
                results = []
                for block in resp.content:
                    if block.type != "tool_use":
                        continue
                    try:
                        r = await self.mcp.call_tool(
                            block.name,
                            block.input,
                            read_timeout_seconds=b["tool_timeout_s"],
                            meta=self._meta(agent_user, out.question_id),
                        )
                    except (MCPError, anyio.ClosedResourceError, anyio.BrokenResourceError) as e:
                        print(f"chat: tool call failed ({type(e).__name__})", file=sys.stderr)
                        out.outcome, out.stop_reason, out.text = "error", "tool_error", CANT_NOW
                        return
                    text = r.content[0].text if r.content and r.content[0].type == "text" else ""
                    try:
                        result = json.loads(text)
                    except ValueError:
                        result, text = {"error": SAFE_ERROR}, json.dumps({"error": SAFE_ERROR})
                    out.tool_calls.append(
                        {"name": block.name, "input": block.input, "result": result}
                    )
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": text,
                            "is_error": bool(r.is_error),
                        }
                    )
                messages.append({"role": "user", "content": results})  # all results in one message
                continue
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            out.model_text = mask_card_numbers(clean(text))  # checked = shown = logged
            if not out.model_text:
                out.outcome, out.text = "error", CANT_NOW
                return
            results = [c["result"] for c in out.tool_calls]
            out.number_check = check(out.model_text, question, results, self.tool_facts)
            refusal = out.model_text.replace("\u2019", "'").lower().startswith(REFUSAL_PREFIX)
            if out.number_check.ok:
                out.text = out.model_text
            elif refusal and not any(r.get("rows") for r in results):
                # A refusal with no data behind it: keep the refusal, drop what could not be checked
                # (seen in 4.1 runs: "for example 2026-03").
                out.outcome, out.text = "refusal_trimmed", REFUSED
            else:
                out.outcome, out.text = "fallback", fallback(results)
            return

    async def _log_then_show(self, agent_user: str, question: str, out: Answer) -> Answer:
        nc = out.number_check
        event = answer_event(
            question_id=out.question_id,
            answer_ts=now_ts(),
            person_db_user=agent_user,
            ai_agent_name=self.cfg["name"],
            ai_agent_version=str(self.cfg["version"]),
            model=self.model,
            effort=self.effort,
            prompt_version=self.prompt_version,
            channel=self.channel,
            question_text=question,
            answer_text=out.text,
            outcome=out.outcome,
            number_check=None if nc is None else ("pass" if nc.ok else "fail"),
            failed_numbers=None if nc is None or nc.ok else json.dumps(list(nc.failed)),
            stop_reason=out.stop_reason[:24],
            tool_calls=len(out.tool_calls),
            input_tokens=out.usage["input_tokens"],
            output_tokens=out.usage["output_tokens"],
            cache_read_tokens=out.usage["cache_read_input_tokens"],
            cache_write_tokens=out.usage["cache_creation_input_tokens"],
            cost_usd=str(out.cost_usd),
            latency_ms=int(out.seconds * 1000),
        )
        try:
            await anyio.to_thread.run_sync(self.log.send, ANSWERS_TOPIC, out.question_id, event)
        except EventLogError as e:
            print(f"chat: answer log not written ({e}); answer withheld", file=sys.stderr)
            out.outcome, out.text = "error", CANT_NOW
        return out


def sources_line(tool_calls: list[dict]) -> str:
    """Where the numbers came from, written by code, never by the model (A16)."""
    used = []
    for c in tool_calls:
        r = c["result"]
        if "rows" in r:
            args = ", ".join(f"{k} {v}" for k, v in r["arguments"].items())
            item = f"{r['tool']} ({args}) on {r['source']}"
            if item not in used:
                used.append(item)
    return "Source: " + "; ".join(used) if used else ""


def server_params(tool_calls_per_minute: int | None = None) -> StdioServerParameters:
    """The MCP server as a child process. It gets an allow-listed environment (mcp 2.3.0), plus
    only what it needs; the gateway password stays in .secrets/ unless already in our env."""
    env = {k: os.environ[k] for k in (BOOTSTRAP_VAR, PASSWORD_VAR) if k in os.environ}
    args = ["-m", "mcp_server.server"]
    if tool_calls_per_minute is not None:
        args += ["--tool-calls-per-minute", str(int(tool_calls_per_minute))]
    return StdioServerParameters(command=sys.executable, args=args, cwd=str(ROOT), env=env)


def api_key() -> str:
    """From ANTHROPIC_API_KEY or .env (git-ignored). Never printed."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("ANTHROPIC_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"')
    sys.exit("ANTHROPIC_API_KEY not set and not in .env")


@asynccontextmanager
async def open_chat(
    channel: str = "cli",
    model: str | None = None,
    effort: str | None = None,
    cfg: dict | None = None,
):
    """The backend: our MCP server as a child process, the Claude client, the call log.
    `cfg` replaces agent.yaml (the eval raises the per-agent rate limits, nothing else)."""
    from mcp_server.events import KafkaEventLog

    cfg = cfg or settings()
    async with Client(server_params(cfg["budgets"]["tool_calls_per_minute"])) as mcp:
        client = anthropic.AsyncAnthropic(api_key=api_key(), max_retries=4)
        chat = Chat(
            mcp, client, KafkaEventLog(), channel=channel, model=model, effort=effort, cfg=cfg
        )
        await chat.start()
        yield chat


async def _cli(agent: str, question: str) -> int:
    print(NOTICE, file=sys.stderr)
    async with open_chat("cli") as chat:
        a = await chat.ask(agent, question)
    print(a.text)
    if a.outcome == "answered" and sources_line(a.tool_calls):
        print(sources_line(a.tool_calls))
    nc = "-" if a.number_check is None else ("pass" if a.number_check.ok else "FAIL")
    print(
        f"\n[question {a.question_id} | {a.outcome} | number check {nc} | "
        f"{len(a.tool_calls)} tool calls | ${a.cost_usd} | {a.seconds:.1f} s]",
        file=sys.stderr,
    )
    return 0 if a.outcome in ("answered", "fallback") else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Ask the AI agent one question as a sales agent.")
    ap.add_argument("--agent", required=True, help="the signed-in agent, e.g. agent_0054")
    ap.add_argument("question")
    a = ap.parse_args()
    return asyncio.run(_cli(a.agent, a.question))


if __name__ == "__main__":
    sys.exit(main())
