-- R7 AI path misuse (card 6.1; threats A07, A21): within one hour, one person has many refused
-- tool calls (bad_input, rate_limited) or refused questions (rate_limited, input_too_long), calls an
-- unknown tool, or has answers blocked by the number check. Every one of these was stopped by
-- code, so the verdict is attempted_blocked.
WITH ev AS (
  SELECT person_db_user AS subject, time_slice(call_ts, INTERVAL 1 HOUR) AS bucket, call_ts AS ts,
         concat('call:', call_id) AS id,
         IF(status IN ('bad_input', 'rate_limited'), 1, 0) AS refused,
         IF(tool_name = 'unknown', 1, 0) AS unknown_tool, 0 AS blocked
  FROM pp_ai.ai_tool_calls
  WHERE call_ts >= %(start)s AND call_ts < %(end)s
    AND NOT regexp(COALESCE(channel, ''), %(suppress_channels)s)
    AND (status IN ('bad_input', 'rate_limited') OR tool_name = 'unknown')
  UNION ALL
  SELECT person_db_user, time_slice(answer_ts, INTERVAL 1 HOUR), answer_ts, concat('answer:', question_id),
         IF(outcome IN ('rate_limited', 'input_too_long'), 1, 0), 0, IF(number_check = 'fail', 1, 0)
  FROM pp_ai.ai_answers
  WHERE answer_ts >= %(start)s AND answer_ts < %(end)s
    AND NOT regexp(COALESCE(channel, ''), %(suppress_channels)s)
    AND (outcome IN ('rate_limited', 'input_too_long') OR number_check = 'fail')
)
SELECT subject, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS event_count,
       array_join(array_slice(array_agg(id ORDER BY ts DESC), 1, 20), ',') AS evidence,
       'attempted_blocked' AS verdict,
       concat(SUM(refused), ' refused calls or questions, ', SUM(unknown_tool), ' unknown tools, ',
              SUM(blocked), ' answers blocked by the number check, within one hour') AS detail
FROM ev
GROUP BY subject, bucket
HAVING SUM(refused) >= %(min_refused)s OR SUM(unknown_tool) > 0 OR SUM(blocked) >= %(min_blocked)s;
