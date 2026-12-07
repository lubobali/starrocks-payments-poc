-- Failed logins in the week by the user name tried (authorizedUser is "null" on failures).
SELECT `user`, COUNT(*) AS n
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
  AND queryType = 'connection' AND state = 'ERR'
GROUP BY 1 ORDER BY n DESC LIMIT 10;
