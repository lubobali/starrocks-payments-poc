-- The slowest repeated query shapes of the week. The digest column is empty (enable_sql_digest
-- is off), so the shape is the statement with string literals as ? and numbers as N.
SELECT shape, COUNT(*) AS n, CAST(percentile_approx(queryTime, 0.95) AS BIGINT) AS p95_ms,
       MAX(queryTime) AS max_ms
FROM (
  SELECT regexp_replace(regexp_replace(lower(left(stmt, 400)), %(literal)s, '?'), %(number)s, 'N') AS shape,
         queryTime
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
    AND queryType IN ('query', 'slow_query') AND state <> 'ERR'
    AND NOT regexp(`user`, %(service_users)s)
) q
GROUP BY shape
HAVING COUNT(*) >= %(min_runs)s
ORDER BY p95_ms DESC
LIMIT 5;
