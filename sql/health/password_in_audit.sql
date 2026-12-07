-- A password in clear text in the audit log (StarRocks masks CREATE / ALTER USER; this proves it).
SELECT COUNT(*) AS n
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
  AND regexp(lower(stmt), %(clear_password)s);
