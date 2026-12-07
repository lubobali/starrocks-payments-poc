-- Statements by people and the AI gateway in the week, and how many failed. Service users
-- (loaders, the watcher, this check, root) are left out: their work is operations.
SELECT COUNT(*) AS total, SUM(IF(state = 'ERR', 1, 0)) AS errors
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
  AND queryType IN ('query', 'slow_query')
  AND NOT regexp(`user`, %(service_users)s);
