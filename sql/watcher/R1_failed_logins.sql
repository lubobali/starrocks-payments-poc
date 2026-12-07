-- R1 failed logins (card 6.1). Many failed logins for one user in a 10-minute slice (T1110).
-- Verdict: suspected when the same user then logged in fine within 10 minutes (a guess may have
-- worked; the same second counts, seen in the demo on Dec 7), else attempted_blocked. Failed logins have authorizedUser "null": the name tried is in `user`.
-- Columns (every rule): subject, first_seen, last_seen, event_count, evidence, verdict, detail.
WITH f AS (
  SELECT `user` AS subject, time_slice(`timestamp`, INTERVAL 10 MINUTE) AS bucket, `timestamp` AS ts,
         queryId
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
    AND queryType = 'connection' AND state = 'ERR'
), g AS (
  SELECT subject, bucket, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS n,
         array_join(array_slice(array_agg(concat('audit:', queryId) ORDER BY ts DESC), 1, 20), ',') AS evidence
  FROM f
  GROUP BY subject, bucket
  HAVING COUNT(*) >= %(min_failures)s
), ok AS (
  SELECT `user` AS subject, `timestamp` AS ts
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < DATE_ADD(%(end)s, INTERVAL 10 MINUTE)
    AND queryType = 'connection' AND state = 'OK'
)
SELECT g.subject, g.first_seen, g.last_seen, g.n AS event_count, g.evidence,
       IF(COUNT(ok.ts) > 0, 'suspected', 'attempted_blocked') AS verdict,
       concat(g.n, ' failed logins within 10 minutes',
              IF(COUNT(ok.ts) > 0, '; then a successful login as the same user', '; no successful login after them')) AS detail
FROM g
LEFT JOIN ok ON ok.subject = g.subject AND ok.ts >= g.last_seen
            AND ok.ts <= DATE_ADD(g.last_seen, INTERVAL 10 MINUTE)
GROUP BY g.subject, g.bucket, g.first_seen, g.last_seen, g.n, g.evidence;
