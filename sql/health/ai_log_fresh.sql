-- The newest gateway query in the audit log against the newest row in the AI call log: if the
-- gateway ran queries and the call log stopped, its loader is down (card 4.2).
SELECT
  (SELECT MAX(`timestamp`) FROM starrocks_audit_db__.starrocks_audit_tbl__
    WHERE `timestamp` >= %(now)s - INTERVAL 1 DAY AND `timestamp` <= %(now)s
      AND `user` = 'pp_mcp_gateway' AND queryType IN ('query', 'slow_query')) AS gateway_newest,
  (SELECT MAX(call_ts) FROM pp_ai.ai_tool_calls
    WHERE call_ts >= %(now)s - INTERVAL 1 DAY AND call_ts <= %(now)s) AS calls_newest;
