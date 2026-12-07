-- Who did the AI act for (card 4.2, Santander IND3311): successful tool calls per person in the
-- week, and whether StarRocks' own audit log says the query ran as that person (EXECUTE AS).
SELECT c.person_db_user AS person, COUNT(*) AS calls,
       SUM(IF(a.queryId IS NULL, 1, 0)) AS not_in_audit,
       SUM(IF(a.queryId IS NOT NULL
              AND replace(split_part(a.authorizedUser, '@', 1), '''', '') <> c.person_db_user, 1, 0)) AS ran_as_someone_else
FROM pp_ai.ai_tool_calls c
LEFT JOIN starrocks_audit_db__.starrocks_audit_tbl__ a
  ON a.queryId = c.query_id AND a.`timestamp` >= %(start)s - INTERVAL 1 DAY
WHERE c.call_ts >= %(start)s AND c.call_ts < %(settled)s
  AND c.status = 'ok' AND NOT regexp(c.channel, %(suppress_channels)s)
GROUP BY c.person_db_user
ORDER BY calls DESC;
