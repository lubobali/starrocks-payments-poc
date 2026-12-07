-- The AI agent's call log (card 4.2). Safe to re-run. Run as root, after 08_security.sql and
-- 09_audit.sql (they create the pp_loader and pp_auditor roles).
--
-- Two identities on every row: the PERSON the AI acted for (the agent's StarRocks user) and the
-- AI AGENT that acted (name, version, model). Rows arrive from Redpanda by Routine Load
-- (sql/14_* and sql/15_*_routine_load.sql), not by INSERT: the StarRocks docs warn that
-- frequent small INSERTs create too many data versions (docs/loading/InsertInto, checked
-- Dec 6, 2026).
-- Primary Key tables: a replayed event replaces its own row (tested on 4.1.8), never doubles it.
-- ai_tool_calls.query_id = the StarRocks queryId of the tool's SELECT (SELECT last_query_id() on
-- the same session), so sql/reports/ai_acted_for.sql joins the audit table on it.
-- Classes per column: docs/data-classification.yaml. Readable only by pp_auditor.

CREATE DATABASE IF NOT EXISTS pp_ai;

CREATE TABLE IF NOT EXISTS pp_ai.ai_tool_calls (
  call_id VARCHAR(36) NOT NULL COMMENT "One tool call (UUID, made by the MCP server)",
  call_ts DATETIME NOT NULL COMMENT "When the server received the call (UTC)",
  question_id VARCHAR(36) COMMENT "The chat question this call belongs to (ai_answers)",
  person_db_user VARCHAR(32) COMMENT "Who the AI acted for: the agent's StarRocks user",
  ai_agent_name VARCHAR(64) COMMENT "Which AI agent acted",
  ai_agent_version VARCHAR(32) COMMENT "Its version (mcp_server/agent.yaml)",
  model VARCHAR(64) COMMENT "Claude model that chose the tool",
  channel VARCHAR(16) COMMENT "cli, web, demo, eval, check, load or attack",
  server_version VARCHAR(32) COMMENT "MCP server version",
  tool_name VARCHAR(64) COMMENT "Tool, only if it exists in tools.yaml; else unknown",
  tool_version INT COMMENT "Tool version from tools.yaml",
  tool_args VARCHAR(512) COMMENT "Arguments after validation (JSON); empty when refused",
  raw_args_sha256 VARCHAR(64) COMMENT "SHA-256 of the arguments as sent; their text is never logged",
  status VARCHAR(24) COMMENT "ok, no_data, bad_input, rate_limited or error",
  query_id VARCHAR(64) COMMENT "StarRocks queryId of the tool SELECT; joins the audit table",
  result_rows INT COMMENT "Rows returned to the model",
  result_sha256 VARCHAR(64) COMMENT "SHA-256 of the exact result the model read",
  latency_ms INT COMMENT "Server time for the call"
) PRIMARY KEY (call_id, call_ts)
COMMENT "Every AI tool call: who it acted for, which AI, which tool (card 4.2)"
PARTITION BY date_trunc('day', call_ts)
DISTRIBUTED BY HASH(call_id)
PROPERTIES (
  "replication_num" = "1",
  "partition_retention_condition" = "call_ts >= CURRENT_DATE() - INTERVAL 18 MONTH"
);

CREATE TABLE IF NOT EXISTS pp_ai.ai_answers (
  question_id VARCHAR(36) NOT NULL COMMENT "One chat question (UUID, made by the chat backend)",
  answer_ts DATETIME NOT NULL COMMENT "When the answer was shown (UTC)",
  person_db_user VARCHAR(32) COMMENT "Who asked: the agent's StarRocks user",
  ai_agent_name VARCHAR(64) COMMENT "Which AI agent answered",
  ai_agent_version VARCHAR(32) COMMENT "Its version",
  model VARCHAR(64) COMMENT "Claude model",
  effort VARCHAR(8) COMMENT "Effort setting",
  prompt_version VARCHAR(16) COMMENT "Hash of system prompt, glossary, tools.yaml and agent.yaml",
  channel VARCHAR(16) COMMENT "cli, web, demo, eval, check, load or attack",
  question_text VARCHAR(1000) COMMENT "The question, cleaned and capped",
  answer_text VARCHAR(4000) COMMENT "The answer the agent saw, cleaned and capped",
  outcome VARCHAR(24) COMMENT "answered, fallback, refusal_trimmed, rate_limited, budget, input_too_long or error",
  number_check VARCHAR(8) COMMENT "pass or fail",
  failed_numbers VARCHAR(512) COMMENT "Numbers in the model's answer no tool returned",
  stop_reason VARCHAR(24) COMMENT "Claude API stop reason, or our own limit",
  tool_calls INT COMMENT "Tool calls for this question",
  input_tokens INT COMMENT "Input tokens, not cached",
  output_tokens INT COMMENT "Output tokens",
  cache_read_tokens INT COMMENT "Input tokens read from the prompt cache",
  cache_write_tokens INT COMMENT "Input tokens written to the prompt cache",
  cost_usd DECIMAL(12, 6) COMMENT "API cost of this question",
  latency_ms INT COMMENT "Time from question to shown answer"
) PRIMARY KEY (question_id, answer_ts)
COMMENT "Every AI answer and whether its numbers were checked (card 4.2)"
PARTITION BY date_trunc('day', answer_ts)
DISTRIBUTED BY HASH(question_id)
PROPERTIES (
  "replication_num" = "1",
  "partition_retention_condition" = "answer_ts >= CURRENT_DATE() - INTERVAL 18 MONTH"
);

-- The loader can only add rows; only the auditor role reads them. Agents and the gateway get nothing.
GRANT INSERT ON TABLE pp_ai.ai_tool_calls TO ROLE pp_loader;
GRANT INSERT ON TABLE pp_ai.ai_answers TO ROLE pp_loader;
GRANT SELECT ON TABLE pp_ai.ai_tool_calls TO ROLE pp_auditor;
GRANT SELECT ON TABLE pp_ai.ai_answers TO ROLE pp_auditor;
