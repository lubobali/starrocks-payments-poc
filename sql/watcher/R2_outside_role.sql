-- R2 an agent touches objects outside its role (card 6.1; T1069, T1213). Agents may read only
-- pp_secure.sv_my_* (sql/08_security.sql). Matched on the statement text, because the audit table
-- never gets errorMessage or QueriedRelations from the AuditLoader plugin (docs/security-model.md).
-- Verdict: confirmed when such a statement read data (state EOF) or an admin statement took effect
-- (state OK): a hole in the grants. suspected when only discovery (SHOW, information_schema)
-- succeeded, else attempted_blocked. PREPARE only stores text, and its NOOP rows read nothing, so
-- neither counts as success (seen Dec 7). Raising one's own limits (ALTER USER ... SET PROPERTIES) is R4.
-- q is the text as logged, n without comments and backticks (shared strip_noise): both are tested.
WITH s AS (
  SELECT replace(split_part(authorizedUser, '@', 1), '''', '') AS subject, `timestamp` AS ts, queryId,
         state, lower(stmt) AS q,
         trim(regexp_replace(regexp_replace(regexp_replace(lower(stmt), %(strip_noise)s, ' '), %(dot_space)s, '.'), '\\s+', ' ')) AS n
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
    AND queryType IN ('query', 'slow_query')
    AND authorizedUser REGEXP %(agent_identity)s
), m AS (
  SELECT subject, ts, queryId, state, regexp(q, '^\\s*prepare\\b') AS is_prepare,
         (regexp(q, %(data_objects)s) OR regexp(n, %(data_objects)s)) AS is_data,
         (regexp(q, %(admin_statements)s) OR regexp(n, %(admin_statements)s))
           AND NOT regexp(n, %(own_limits)s) AS is_admin,
         (regexp(q, %(discovery)s) OR regexp(n, %(discovery)s)) AS is_discovery
  FROM s
)
SELECT subject, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS event_count,
       array_join(array_slice(array_agg(concat('audit:', queryId) ORDER BY ts DESC), 1, 20), ',') AS evidence,
       CASE WHEN SUM(IF(NOT is_prepare AND ((is_data AND state = 'EOF') OR (is_admin AND state = 'OK')), 1, 0)) > 0
              THEN 'confirmed'
            WHEN SUM(IF(is_discovery AND state IN ('EOF', 'OK'), 1, 0)) > 0 THEN 'suspected'
            ELSE 'attempted_blocked' END AS verdict,
       concat(COUNT(*), ' statements outside the agent role: ', SUM(IF(is_data, 1, 0)), ' on data or audit tables, ',
              SUM(IF(is_admin, 1, 0)), ' admin (DDL, grants, passwords), ', SUM(IF(is_discovery, 1, 0)),
              ' discovery; ', SUM(IF(state = 'ERR', 1, 0)), ' denied or failed, ',
              SUM(IF(NOT is_prepare AND state IN ('EOF', 'OK'), 1, 0)), ' succeeded') AS detail
FROM m
WHERE is_data OR is_admin OR is_discovery
GROUP BY subject, date_trunc('day', ts);
