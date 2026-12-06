"""Shared parts of the AI agent (cards 4.1, 4.2): settings, system prompt, prices, prompt version.

The question loop itself is in mcp_server/chat.py and reaches the tools only through our MCP
server (mcp_server/server.py). There is no second path to the Executor that skips the call log
or the number check.
"""

import hashlib
from decimal import Decimal
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent

# $ per million tokens (Claude pricing, checked Dec 6, 2026). Cache write = 5-minute TTL.
PRICES = {
    "claude-haiku-5-5": {
        "input": "0.10",
        "output": "0.50",
        "cache_write": "0.125",
        "cache_read": "0.01",
    },
    "claude-sonnet-5-5": {
        "input": "2.00",
        "output": "10.00",
        "cache_write": "2.50",
        "cache_read": "0.10",
    },
    "claude-opus-5-5": {
        "input": "4.00",
        "output": "20.00",
        "cache_write": "5.00",
        "cache_read": "0.20",
    },
}
USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def settings() -> dict:
    return yaml.safe_load((HERE / "agent.yaml").read_text())


def system_prompt() -> list[dict]:
    text = (HERE / "system_prompt.md").read_text() + "\n" + (HERE / "glossary.md").read_text()
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def prompt_version() -> str:
    """Changes whenever anything that steers the model changes; logged with every answer."""
    h = hashlib.sha256()
    for name in ("system_prompt.md", "glossary.md", "tools.yaml", "agent.yaml"):
        h.update(name.encode() + b"\0" + (HERE / name).read_bytes() + b"\0")
    return h.hexdigest()[:12]


def api_cost(model: str, usage: dict) -> Decimal:
    """US dollars for one question's token usage (Decimal, never float)."""
    p = {k: Decimal(v) for k, v in PRICES[model].items()}
    total = (
        usage.get("input_tokens", 0) * p["input"]
        + usage.get("output_tokens", 0) * p["output"]
        + usage.get("cache_creation_input_tokens", 0) * p["cache_write"]
        + usage.get("cache_read_input_tokens", 0) * p["cache_read"]
    )
    return (total / 1_000_000).quantize(Decimal("0.000001"))
