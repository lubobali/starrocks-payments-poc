# mcp_server
The AI agent: fixed read-only tools (card 4.1), our own MCP server, the chat backend, the number
check and the call log (card 4.2). ADR 0003; docs and proof in [docs/ai-agent.md](../docs/ai-agent.md).

- `tools.yaml`, `tools.py`: the 5 tools (SQL, parameters, columns, versions); argument checks; runs a
  tool as the asking agent (gateway, `EXECUTE AS`, prepared statement) and returns its StarRocks queryId
- `server.py`: the MCP server (stdio, low-level `Server`, mcp 2.3.0): lists the 5 tools, takes the
  agent from `_meta`, rate-limits per agent, logs every call before answering
- `chat.py`: the chat backend: budgets, the Claude loop through MCP, the number check, the answer log
- `number_check.py`: every number in an answer must come from this question's tool results
- `events.py`: the call log writer (Redpanda, confirmed, or the answer is withheld)
- `agent.py`, `agent.yaml`: model, effort, budgets, prices, prompt version
- `system_prompt.md`, `glossary.md`: what the model is told

Run: `make ask AGENT=agent_0054 Q="What did I earn in 2026-11?"`, `make demo`.
Checks: `uv run pytest -q tests/test_tools.py tests/test_mcp_server.py tests/test_chat.py
tests/test_number_check.py tests/test_events.py`, `make tools-check`, `make ai-log-check`, `make eval`.
