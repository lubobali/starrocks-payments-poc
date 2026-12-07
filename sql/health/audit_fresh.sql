-- The newest audit row: the audit loader flushes every 60 s while StarRocks answers queries.
SELECT MAX(`timestamp`) AS newest
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= %(now)s - INTERVAL 1 DAY AND `timestamp` <= %(now)s;
