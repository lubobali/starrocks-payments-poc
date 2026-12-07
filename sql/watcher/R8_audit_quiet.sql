-- R8 the audit trail goes quiet (card 6.1; T1562 Impair Defenses; "instrument quiet failure").
-- No new audit row for `quiet_minutes` while this very query runs (so the FE answers). The
-- watcher's own queries are logged too, so on a schedule shorter than quiet_minutes a gap means
-- the loader stopped. No evidence rows: the missing rows are the evidence.
SELECT 'starrocks_audit_tbl__' AS subject,
       COALESCE(MAX(`timestamp`), DATE_SUB(%(now)s, INTERVAL 1 DAY)) AS first_seen,
       %(now)s AS last_seen, 0 AS event_count, '' AS evidence, 'suspected' AS verdict,
       concat('no audit rows since ', COALESCE(CAST(MAX(`timestamp`) AS VARCHAR), 'a day ago'),
              ' (', COALESCE(TIMESTAMPDIFF(MINUTE, MAX(`timestamp`), %(now)s), 1440), ' minutes)') AS detail
FROM starrocks_audit_db__.starrocks_audit_tbl__
WHERE `timestamp` >= DATE_SUB(%(now)s, INTERVAL 1 DAY) AND `timestamp` <= %(now)s
HAVING MAX(`timestamp`) IS NULL OR MAX(`timestamp`) < DATE_SUB(%(now)s, INTERVAL %(quiet_minutes)s MINUTE);
