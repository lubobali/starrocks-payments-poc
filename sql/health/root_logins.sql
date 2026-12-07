-- Successful root logins in the week, by client address (port removed).
SELECT split_part(clientIp, ':', 1) AS client, COUNT(*) AS n
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
  AND queryType = 'connection' AND `user` = 'root' AND state <> 'ERR'
GROUP BY 1 ORDER BY n DESC;
