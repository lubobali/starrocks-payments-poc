"""PennyPerfect's own MCP server (card 4.2, ADR 0003): the 5 fixed tools, nothing else.

    uv run python -m mcp_server.server        (stdio; started by the chat backend, never by hand)

Low-level `mcp.server.Server` (mcp 2.3.0) over stdio, so the input schemas are exactly ours and
there is no network port. No resources, prompts, sampling or other capabilities.

Who the call is for: `_meta["pennyperfect/agent_user"]`, set by the chat backend from the signed-in
session on every call. The model only produces a tool name and arguments; it cannot set `_meta`,
and no tool has an identity argument (strict schemas, additionalProperties false). A call with no
or a malformed identity is a backend bug: it fails as a generic protocol error (-32603) and opens
no StarRocks session. One server serves every agent: identity per call, no per-user state except
the rate-limit counters (a process per chat would cost 69 MB each, measured Dec 6, 2026).

Every call that names a valid agent, also refused or rate-limited ones, is logged
(mcp_server/events.py) before the result goes back; if the log cannot be written, the model gets
the safe error instead of the data. A call without a valid identity is not logged (there is no
person to log it for): it opens no session, returns a generic protocol error and goes to stderr.
"""

import sys
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable

import anyio
from mcp import types
from mcp.server import Server, ServerRequestContext

from mcp_server.agent import settings
from mcp_server.events import (
    TOOL_CALLS_TOPIC,
    EventLogError,
    now_ts,
    sha256_json,
    tool_call_event,
)
from mcp_server.tools import AGENT_USER, SAFE_ERROR, CallInfo, Executor, claude_tools, result_json

SERVER_NAME = "pennyperfect-tools"
SERVER_VERSION = "1.0.0"
META = "pennyperfect/"  # our _meta keys; io.modelcontextprotocol/* are the protocol's
RATE_LIMITED = "Too many tool calls in the last minute. Please wait a minute and ask again."


class RateLimiter:
    """At most `limit` events per key in any `seconds` window. In memory, one process (5.1 scales
    it out). Thread-safe enough for anyio: only touched on the event loop."""

    def __init__(self, limit: int, seconds: float, clock: Callable[[], float] = time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self._hits: dict[str, deque] = defaultdict(deque)

    def has_room(self, key: str) -> bool:
        now, hits = self.clock(), self._hits[key]
        while hits and now - hits[0] >= self.seconds:
            hits.popleft()
        return len(hits) < self.limit

    def hit(self, key: str) -> None:
        self._hits[key].append(self.clock())

    def allow(self, key: str) -> bool:
        if not self.has_room(key):
            return False
        self.hit(key)
        return True


def allow_all(limiters: list[RateLimiter], key: str) -> bool:
    """Counts the event in every limiter only if all of them have room (a refusal costs nothing)."""
    if not all(rl.has_room(key) for rl in limiters):
        return False
    for rl in limiters:
        rl.hit(key)
    return True


def _meta_str(meta: dict, key: str, cap: int = 64) -> str | None:
    v = meta.get(META + key)
    return v[:cap] if isinstance(v, str) else None


def build_server(
    executor: Executor,
    log,
    limiter: RateLimiter | None = None,
    max_parallel: int | None = None,
) -> Server:
    if limiter is None:
        limiter = RateLimiter(settings()["budgets"]["tool_calls_per_minute"], 60)
    # How many tool calls this process runs at once (card 5.1). Before, anyio's default thread
    # pool (40) decided it by accident. Calls over the limit wait here, in order; StarRocks' query
    # queue is the cluster-wide ceiling behind it (sql/12_resource_groups.sql).
    tool_slots = anyio.CapacityLimiter(
        max_parallel or settings()["capacity"]["max_parallel_tool_calls"]
    )
    tool_defs = [
        types.Tool(
            name=d["name"],
            description=d["description"],
            input_schema=d["input_schema"],
            annotations=types.ToolAnnotations(
                read_only_hint=True, destructive_hint=False, open_world_hint=False
            ),
        )
        for d in claude_tools(executor.tools)
    ]

    async def list_tools(ctx: ServerRequestContext, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tool_defs)

    async def call_tool(ctx: ServerRequestContext, params: types.CallToolRequestParams):
        t0 = time.monotonic()
        meta = ctx.meta or {}
        agent_user = meta.get(META + "agent_user")
        if not isinstance(agent_user, str) or not AGENT_USER.fullmatch(agent_user):
            print("server: call refused: no valid caller identity in _meta", file=sys.stderr)
            raise ValueError("no valid caller identity")
        args = params.arguments or {}
        tool = executor.tools.get(params.name)

        if not limiter.allow(agent_user):
            result, info = {"error": RATE_LIMITED}, CallInfo("rate_limited")
        else:
            result, info = await anyio.to_thread.run_sync(
                executor.run_logged, agent_user, params.name, args, limiter=tool_slots
            )
        text = result_json(result)
        event = tool_call_event(
            call_id=str(uuid.uuid4()),
            call_ts=now_ts(),
            question_id=_meta_str(meta, "question_id", 36),
            person_db_user=agent_user,
            ai_agent_name=_meta_str(meta, "ai_agent_name"),
            ai_agent_version=_meta_str(meta, "ai_agent_version", 32),
            model=_meta_str(meta, "model"),
            channel=_meta_str(meta, "channel", 16),
            server_version=SERVER_VERSION,
            tool_name=tool.name if tool else "unknown",
            tool_version=tool.version if tool else None,
            tool_args=result_json(info.args) if info.args is not None else "",
            raw_args_sha256=sha256_json(args),
            status=info.status,
            query_id=info.query_id,
            result_rows=info.rows,
            result_sha256=sha256_json(result),
            latency_ms=int((time.monotonic() - t0) * 1000),
        )
        try:
            await anyio.to_thread.run_sync(log.send, TOOL_CALLS_TOPIC, event["call_id"], event)
        except EventLogError as e:
            print(f"server: call log not written ({e}); result withheld", file=sys.stderr)
            text, result = result_json({"error": SAFE_ERROR}), {"error": SAFE_ERROR}
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)], is_error="error" in result
        )

    return Server(
        SERVER_NAME, version=SERVER_VERSION, on_list_tools=list_tools, on_call_tool=call_tool
    )


def main() -> None:
    import argparse

    from mcp.server.stdio import stdio_server

    from mcp_server.events import KafkaEventLog

    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--tool-calls-per-minute",
        type=int,
        default=settings()["budgets"]["tool_calls_per_minute"],
        help="per agent; only the eval raises it (its load is many questions for one agent)",
    )
    limit = ap.parse_args().tool_calls_per_minute
    server = build_server(Executor(), KafkaEventLog(), RateLimiter(limit, 60))

    async def run() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)


if __name__ == "__main__":
    main()
