-- R3 error burst (card 6.1). Many failed statements from one person in a 10-minute slice: the
-- shape of probing (side channels, threat T08; guessing names). Load is left out: queue timeouts
-- (they wait the full query_queue_pending_timeout_second; their code is INTERNAL_ERR, so they are
-- told apart by pendingTimeMs, found in card 7.2), memory, cancel and timeout codes (card 5.1).
-- Load that has no code of its own (resource group "Exceed concurrency limit", also INTERNAL_ERR
-- with pendingTimeMs -1; 150 agents at 22:02 on Dec 6) is told apart by its shape: many people
-- fail together. So when at least `crowd_min` other people failed in the same 10 minutes, a person
-- fires only with `factor` times their median errors (one prober stands out, a crowd does not).
-- With fewer, the threshold alone decides, so two or three people probing at once still fire.
WITH e AS (
  SELECT replace(split_part(authorizedUser, '@', 1), '''', '') AS subject,
         time_slice(`timestamp`, INTERVAL 10 MINUTE) AS bucket, `timestamp` AS ts, queryId
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s
    AND queryType IN ('query', 'slow_query') AND state = 'ERR'
    AND NOT regexp(COALESCE(errorCode, ''), %(load_error_codes)s)
    AND COALESCE(pendingTimeMs, 0) < %(queue_timeout_ms)s
)
, g AS (
  SELECT subject, bucket, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS n,
         array_join(array_slice(array_agg(concat('audit:', queryId) ORDER BY ts DESC), 1, 20), ',') AS evidence
  FROM e
  WHERE regexp(subject, %(watched_users)s)
  GROUP BY subject, bucket
), peers AS (
  SELECT a.subject, a.bucket, percentile_approx(b.n, 0.5) AS med, COUNT(*) AS others
  FROM g a JOIN g b ON b.bucket = a.bucket AND b.subject <> a.subject
  GROUP BY a.subject, a.bucket
)
SELECT g.subject, g.first_seen, g.last_seen, g.n AS event_count, g.evidence, 'suspected' AS verdict,
       concat(g.n, ' failed statements within 10 minutes (load errors left out); ',
              COALESCE(p.others, 0), ' other people failed in those minutes, median ',
              CAST(ROUND(COALESCE(p.med, 0)) AS BIGINT)) AS detail
FROM g LEFT JOIN peers p ON p.subject = g.subject AND p.bucket = g.bucket
WHERE g.n >= %(min_errors)s
  AND (COALESCE(p.others, 0) < %(crowd_min)s OR g.n >= %(factor)s * p.med);
