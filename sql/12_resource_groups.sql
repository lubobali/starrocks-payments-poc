-- Card 1.4: server-side limits, because session limits are not a wall in 4.1.8 (tested):
--   * any user can raise its own query_timeout (SET query_timeout = 3600);
--   * any user can raise its own max_user_connections (ALTER USER <self> SET PROPERTIES ...):
--     changing another user's properties needs GRANT, your own needs nothing;
--   * any user can choose any resource group by name (SET resource_group = '<name>'): the only
--     check is that the group exists (source: SetStmtAnalyzer, CoordinatorPreprocessor).
-- So the real ceiling for anyone with a SQL login is the highest ceiling of ALL groups. Every
-- group gets one, agents the strictest.
--
-- Sized from the audit table (heaviest finished statements, Dec 5 2026):
--   agents  5.5 CPU s, 100M rows scanned, 102 MB (card 3.2 tests, heavier than real questions)
--   root    36 CPU s, 588M rows, 378 MB (reconciliation, MV refreshes); machine: 7 GB, 10 cores
-- Checked: reconcile.py 17/17 and stream_check pass under these ceilings; a runaway self-join is
-- stopped at 30 CPU s in rg_agents and at 300 CPU s after switching to default_wg.
-- An admin bulk reload that needs more raises default_wg for the load, then sets it back.
-- Card 5.1 measured rg_agents under 300 sessions: see the query queue at the end.
-- Docs: https://docs.starrocks.io/docs/administration/management/resource_management/resource_group/
-- Safe to re-run.

CREATE RESOURCE GROUP IF NOT EXISTS rg_agents
TO (role = 'pp_agent')
WITH (
    "cpu_weight" = "4",                           -- share of CPU when the BE is busy
    "mem_limit" = "30%",                          -- all agent queries together: at most 30% of BE memory
    "concurrency_limit" = "100",                  -- not counted while the queue below is on (card 5.1)
    "big_query_cpu_second_limit" = "30",          -- one query: at most 30 CPU seconds
    "big_query_scan_rows_limit" = "400000000",    -- one query: at most 400M rows read
    "big_query_mem_limit" = "2147483648"          -- one query: at most 2 GB
);

-- Staff, loads and anyone who switches group: ~8x the heaviest real staff query.
ALTER RESOURCE GROUP default_wg WITH (
    "big_query_cpu_second_limit" = "300",
    "big_query_mem_limit" = "4294967296"          -- 4 GB
);

-- Materialized view refreshes (a full rebuild reads all 294M rows).
ALTER RESOURCE GROUP default_mv_wg WITH (
    "big_query_cpu_second_limit" = "600",
    "big_query_mem_limit" = "4294967296"
);

-- ---------- Query queue (card 5.1) ----------
-- Without a queue, query 101 of rg_agents is REJECTED ("Exceed concurrency limit"): 300 agents
-- in one second through the gateway (without the MCP server's cap) lost 195 of 300 calls
-- (Dec 6, 2026). With the queue on, a query over the limit waits instead: 0 of 300 lost. Steady
-- 300 agents at the budget maximum (10 questions a minute each), 0 errors both ways: queue off
-- p95 5.0 s per tool call; queue on p95 0.17 / 0.72 / 1.88 s in three runs
-- (docs/benchmark-300-agents.md). The queue lets fewer queries fight for the CPU at once.
-- StarRocks 4.1 uses Query Queue v2 (FE config enable_query_queue_v2, on by default): slots per
-- BE, and a group's concurrency_limit is then not enforced (StarRocks issue #79822); the queue is
-- the ceiling. Open v2 issues to watch: #77483, #79440. Docs:
-- https://docs.starrocks.io/docs/administration/management/resource_management/query_queues/
-- SET GLOBAL is persisted by the FE. Only SELECTs queue; loads and MV refreshes do not.
SET GLOBAL enable_query_queue_select = true;
SET GLOBAL enable_group_level_query_queue = true;
-- Wait at most 8 s in the queue, then fail: below the MCP tool timeout (15 s, agent.yaml), so the
-- agent gets a clear "try again" instead of a hung call.
SET GLOBAL query_queue_pending_timeout_second = 8;
-- Default 1024 waiting queries; 300 agents at once need 300.
SET GLOBAL query_queue_max_queued_queries = 1024;
-- Rollback, if the queue misbehaves (for example the open v2 issues above), run as root:
--   SET GLOBAL enable_query_queue_select = false;
--   SET GLOBAL enable_group_level_query_queue = false;
-- Then rg_agents rejects query 101 again (concurrency_limit 100): agents get errors at 300 at once,
-- but nothing waits. Remove the SET lines above too, or the next run of this file turns it back on.
