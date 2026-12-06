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
-- Card 5.1 tunes rg_agents under 300 sessions.
-- Docs: https://docs.starrocks.io/docs/administration/management/resource_management/resource_group/
-- Safe to re-run.

CREATE RESOURCE GROUP IF NOT EXISTS rg_agents
TO (role = 'pp_agent')
WITH (
    "cpu_weight" = "4",                           -- share of CPU when the BE is busy
    "mem_limit" = "30%",                          -- all agent queries together: at most 30% of BE memory
    "concurrency_limit" = "100",                  -- at most 100 agent queries running at once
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
