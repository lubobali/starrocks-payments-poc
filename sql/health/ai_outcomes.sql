-- Answer outcomes in the week, synthetic channels left out (load tests, the eval, checks, red team).
SELECT outcome, COUNT(*) AS n
FROM pp_ai.ai_answers
WHERE answer_ts >= %(start)s AND answer_ts < %(end)s
  AND NOT regexp(channel, %(suppress_channels)s)
GROUP BY outcome;
