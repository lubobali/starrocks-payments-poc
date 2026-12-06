-- Who did the AI act for, with which tool, when (card 4.2). Last 24 hours, newest first.
-- Run as the auditor (pp_auditor reads the call log and the audit table, nothing else):
--   SR_USER=security_auditor_demo scripts/sr_sql.sh < sql/reports/ai_acted_for.sql
--
-- acted_for comes from our call log (the signed-in agent the chat backend named);
-- starrocks_ran_as comes from StarRocks' own audit log (EXECUTE AS). They must be the same person:
-- scripts/ai_log_check.py fails if they ever differ or a gateway query has no log row.
-- The cluster runs in UTC (FE time_zone Etc/UTC, checked Dec 6, 2026), like call_ts.
SELECT
  c.call_ts,
  c.person_db_user AS acted_for,
  a.authorizedUser AS starrocks_ran_as,
  a.`user` AS session_user,
  c.ai_agent_name,
  c.ai_agent_version,
  c.model,
  c.channel,
  c.tool_name,
  c.tool_version,
  c.tool_args,
  c.status,
  c.result_rows,
  c.question_id,
  LEFT(a.stmt, 100) AS audited_sql
FROM pp_ai.ai_tool_calls c
LEFT JOIN starrocks_audit_db__.starrocks_audit_tbl__ a
  ON a.queryId = c.query_id
 AND a.`timestamp` >= UTC_TIMESTAMP() - INTERVAL 2 DAY
WHERE c.call_ts >= UTC_TIMESTAMP() - INTERVAL 1 DAY
ORDER BY c.call_ts DESC
LIMIT 50;
