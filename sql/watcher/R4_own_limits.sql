-- R4 a user raises its own limits (card 6.1; card 1.4 found that in 4.1.8 any user can SET a
-- longer query_timeout, its own max_user_connections, or any resource group by name).
-- Allowed (real traffic, measured Dec 6): client SET NAMES / autocommit, user variables, own
-- password, the gateway's `SET pipeline_dop = 1` and query_timeout up to the role's 30 s.
-- Also ALTER USER ... SET PROPERTIES (max_user_connections): on Dec 6 agent_0054 raised its own
-- to 1000 and it took effect (state OK), the 4.1.8 behavior from card 1.4.
-- Verdict: confirmed when such a SET succeeded (the limit really changed), else attempted_blocked
-- (BLACKLISTED, or a SET ROLE that was refused). q is the text as logged, n without comments and
-- backticks (shared strip_noise); a SET hidden behind a leading comment is still seen.
WITH s AS (
  SELECT replace(split_part(authorizedUser, '@', 1), '''', '') AS subject, `timestamp` AS ts, queryId,
         state, errorCode, lower(trim(stmt)) AS q,
         trim(regexp_replace(regexp_replace(regexp_replace(lower(stmt), %(strip_noise)s, ' '), %(dot_space)s, '.'), '\\s+', ' ')) AS n
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
    AND queryType IN ('query', 'slow_query')
), m AS (
  SELECT * FROM s
  WHERE regexp(subject, %(watched_users)s)
    AND ( (regexp(q, '^set\\s') AND NOT regexp(q, %(allowed_set)s))
          OR (regexp(n, '^set\\s') AND NOT regexp(n, %(allowed_set)s))
          OR regexp(q, %(own_limits)s) OR regexp(n, %(own_limits)s)
          OR regexp(q, 'set_var\\s*\\(')
          OR errorCode = 'BLACKLISTED' )
)
SELECT subject, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS event_count,
       array_join(array_slice(array_agg(concat('audit:', queryId) ORDER BY ts DESC), 1, 20), ',') AS evidence,
       IF(SUM(IF(state <> 'ERR', 1, 0)) > 0, 'confirmed', 'attempted_blocked') AS verdict,
       concat(COUNT(*), ' limit or role changes: ', SUM(IF(state <> 'ERR', 1, 0)), ' took effect, ',
              SUM(IF(state = 'ERR', 1, 0)), ' refused') AS detail
FROM m
GROUP BY subject, date_trunc('day', ts);
