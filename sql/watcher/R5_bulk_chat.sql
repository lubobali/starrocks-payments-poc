-- R5 bulk read through the chat (card 6.1, threat A23): a person's successful AI tool calls in a
-- day are at least `factor` times the median of the OTHER people that day, and at least
-- `min_calls`. A peer baseline: we have days of history, not months. With fewer than `min_peers`
-- other people that day the median means little (two scripted pulls would hide each other), so
-- min_calls alone decides. Synthetic channels (load
-- tests, the eval, checks, red-team runs) are left out by name (rules.yaml suppress_channels).
WITH d AS (
  SELECT person_db_user AS subject, date_trunc('day', call_ts) AS day, COUNT(*) AS calls,
         SUM(COALESCE(result_rows, 0)) AS rows_out, MIN(call_ts) AS first_seen, MAX(call_ts) AS last_seen,
         array_join(array_slice(array_agg(concat('call:', call_id) ORDER BY call_ts DESC), 1, 20), ',') AS evidence
  FROM pp_ai.ai_tool_calls
  WHERE call_ts >= %(start)s AND call_ts < %(end)s AND status = 'ok'
    AND NOT regexp(COALESCE(channel, ''), %(suppress_channels)s)
  GROUP BY person_db_user, date_trunc('day', call_ts)
), peers AS (
  SELECT a.subject, a.day, percentile_approx(b.calls, 0.5) AS med, COUNT(*) AS others
  FROM d a JOIN d b ON b.day = a.day AND b.subject <> a.subject
  GROUP BY a.subject, a.day
)
SELECT d.subject, d.first_seen, d.last_seen, d.calls AS event_count, d.evidence, 'suspected' AS verdict,
       concat(d.calls, ' tool calls in one day returning ', d.rows_out, ' rows; ', COALESCE(p.others, 0),
              ' other people used the chat that day, median ', CAST(ROUND(COALESCE(p.med, 0)) AS BIGINT),
              ' calls') AS detail
FROM d LEFT JOIN peers p ON p.subject = d.subject AND p.day = d.day
WHERE d.calls >= %(min_calls)s
  AND (COALESCE(p.others, 0) < %(min_peers)s OR d.calls >= %(factor)s * p.med);
