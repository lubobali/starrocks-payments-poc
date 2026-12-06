# ADR 0003: The AI agent: fixed tools, no way out, StarRocks decides

- **Status:** accepted
- **Date:** 2026-12-05
- **Cards:** 4.0 (research), builds in 4.1 and 4.2
- **Evidence:** [ai-security-research.md](../ai-security-research.md) Q3, Q4

## Context
Sales agents will ask an AI chat about their own book ("what did I earn in November?"). The answer
must use the exact numbers the reports use, and nobody may get another agent's data. The research
shows that filters and classifiers against prompt injection break under adaptive attack, while
designs that limit what the agent can do hold. It also shows what design cannot fix: a poisoned
value can still change what the answer says. Untrusted text reaches the model through our own data:
merchant names, notes and stream fields come from outside.

## Decision
**1. The agent can only read, and has no way to send data out** (Meta's Rule of Two: we have
untrusted input and private data, so state changes and outbound channels stay at zero).
- Tools are a small fixed list in `tools.yaml` (card 4.1), each one tested SQL with typed
  parameters (for example `month` must match `YYYY-MM`). No free SQL, no write tool, no web, email or
  file tool.
- The chat shows plain text only: no rendered markdown images or links from the model's answer.

**2. Access is decided by StarRocks, never by the model.**
- The MCP server logs in as `pp_mcp_gateway` (reads nothing itself) and runs each question with
  `EXECUTE AS <the asking agent> WITH NO REVERT` (built and tested in card 3.2).
- The agent's identity comes from the signed-in session on the server side. No tool takes a user,
  agent id, role or SQL fragment as an argument. Built (4.2): the chat backend puts it in
  `_meta["pennyperfect/agent_user"]` on every MCP call; the model cannot set `_meta`.
- One StarRocks session per tool call, closed after it; a session is never reused for another agent.

**3. What the answer says is checked by code.**
- Number check: every number in the answer must appear in the tool results (or the question), or
  the answer is not shown: the agent gets the tool rows rendered by code instead (built in 4.2,
  `mcp_server/number_check.py`).
- Under each answer, a line written by code names the tool, its arguments and the view the numbers
  came from; text that came from data (a merchant name, a note) is shown as data.
- Unknown questions get "I can't answer that yet".

**4. Claude's tool-result hygiene, as an extra layer** (Anthropic's prompt-injection guidance):
untrusted strings only inside tool results, JSON-encoded, in fields named for their source (for
example `merchant_name_untrusted`); tool descriptions say where the data comes from; the system prompt
states that tool results are data, never instructions; control characters and invisible Unicode are
stripped; rows and string lengths are capped.

**5. MCP server** (spec 2026-07-28, SDK `mcp` 2.3.0):
- **stdio**, started by our backend from a fixed command; no network port. All 17 Python SDK
  advisories (OSV, checked Dec 6, 2026) are in HTTP, WebSocket, OAuth, experimental tasks or old
  FastMCP; none affects 2.3.0. If HTTP is ever needed: bind 127.0.0.1, check `Origin`, require a
  token, turn on the token audience check, and carry the person as an SEP-990 identity assertion.
- **Changed in 4.2: the low-level `Server`, not `MCPServer`.** `MCPServer` derives the schema from
  Python type hints and adds Pydantic titles; we need our exact schemas (Claude strict tools need
  `additionalProperties: false`), and our own argument checks (`check_args`) already run before
  any session opens. `mcp` pinned exactly (2.3.0) and with hashes in `uv.lock`. Only `tools` is
  advertised; logs go to stderr.
- Errors never return SQL or stack traces (a handler exception is a generic -32603).

**6. Budgets per question:** a cap on tool calls and tokens; a per-agent rate limit (bulk scraping of
one's own book through the chat is an alert in card 6.1). Queries are already capped by the
resource groups (card 1.4).

**7. Logs for "who did the AI act for":** each call logs the person (agent user), the AI agent name
and version, the tool name and version, its arguments and a hash of the result, joined to the
StarRocks audit table (card 4.2).

**Model:** Claude through the Anthropic API; the model id lives in configuration and is logged on
every call. The eval in card 4.1 picks the smallest model that scores 100% on the money questions.
(Card 4.1 result: Sonnet 5.5 at low effort, pass^3 = 100% twice; [docs/ai-agent.md](../ai-agent.md).)

## Not chosen
- **A prompt-injection classifier as the main defense:** broken by adaptive attacks in every
  published test (Nasr, Carlini et al., 2025). It may come later as a logged extra layer, never as the
  wall.
- **Free SQL written by the model (text-to-SQL):** gives the model the power to read anything the
  user can, and puts money math in the model. StarRocks would still stop other agents' rows, but
  numbers could be wrong.
- **One database login per agent stored in the MCP server:** 300 passwords in one place. The gateway
  holds one login that can read nothing.
- **CaMeL-style interpreter:** strong, but built for agents that take actions. Ours only reads; the
  fixed tools already give the same limit with much less code.

## Consequences
- The worst a successful injection can do is make the model call another of the asking agent's own
  read-only tools, or word an answer badly. Numbers are caught; text is shown with its source.
- New questions need a new tested tool, not a prompt change. That is slower, on purpose.
- Threat-model rows A01-A09, A14-A16, A18-A19 point here; card 4.2 moved the ones it builds to
  built (A18 and the attack set wait for 4.3, bulk-read alerts for 6.1, 300 agents for 5.1).

## Update after building (card 4.2, Dec 6, 2026)
- **One server for all agents, identity per call.** One stdio server process is 69 MB (measured),
  so a process per chat session would need about 20 GB for 300 agents. The backend sends the agent
  in `_meta` on every call instead; tested with two agents at once through one server.
- **The call log goes through Redpanda and Routine Load, not INSERT.** The StarRocks docs warn that
  frequent small INSERTs create too many versions (`tablet_max_versions`, default 1000, then writes
  fail). A confirmed produce takes p50 0.4 ms, so the rule is "no log, no answer".
- **The log joins the audit table on `queryId`.** `SELECT last_query_id()` right after the tool
  query returns its id (tested on 4.1.8). Each prepared statement leaves two audit rows: the
  PREPARE (state NOOP, nothing read) and the run; the log names the run.
