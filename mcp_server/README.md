# mcp_server
The AI agent's fixed, read-only tools; SQL does the math (card 4.1, ADR 0003). The MCP server
itself comes in card 4.2.

- `tools.yaml`: the 5 tools (SQL, parameters, columns, versions)
- `tools.py`: loads and checks them, checks the model's arguments, runs a tool as the asking agent
- `agent.py`, `agent.yaml`: the Claude loop and the chosen model and effort
- `system_prompt.md`, `glossary.md`: what the model is told

Docs and proof: [docs/ai-agent.md](../docs/ai-agent.md). Checks: `uv run pytest -q tests/test_tools.py`,
`make tools-check`, `make eval`.
