"""Fakes for the MCP server and chat tests (card 4.2): no StarRocks, no Redpanda, no Claude API."""

from types import SimpleNamespace

from mcp_server.tools import CallInfo, load_tools

TOOLS = load_tools()

SOFIA_NOV = {
    "tool": "get_my_earnings",
    "tool_version": 1,
    "source": "pp_secure.sv_my_earnings",
    "arguments": {"month": "2026-11"},
    "month_status": {"2026-11": "closed"},
    "rows": [
        {
            "merchants": 661,
            "transactions": 228402,
            "sales_cents": 1902377155,
            "sales": "$19,023,771.55",
            "refunds_cents": -10000,
            "refunds": "-$100.00",
            "chargebacks_cents": -5000,
            "chargebacks": "-$50.00",
            "residual_cents": 84739300,
            "residual": "$847,393.00",
            "commission_cents": 42369650,
            "commission": "$423,696.50",
        }
    ],
}


class StubExecutor:
    """Records who each call ran as; returns a canned result."""

    def __init__(self, result=None, info=None):
        self.tools = TOOLS
        self.result = result if result is not None else SOFIA_NOV
        self.info = info or CallInfo("ok", {"month": "2026-11"}, "qid-0001", 1)
        self.calls: list[tuple[str, str, dict]] = []

    def run_logged(self, agent_user, tool_name, args):
        self.calls.append((agent_user, tool_name, args))
        return self.result, self.info


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(name, args, block_id="toolu_1"):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=args)


def response(stop_reason, content, tokens=100):
    usage = SimpleNamespace(
        input_tokens=tokens,
        output_tokens=tokens,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    return SimpleNamespace(stop_reason=stop_reason, content=content, usage=usage)


class FakeClaude:
    """AsyncAnthropic stand-in: returns the scripted responses in order, records each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.messages = self

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)
