-- The two AI logs keep pace: an answer that used tools has tool-call rows written at the same
-- time. If one loader stops, its log falls behind the other (card 4.2). Gateway logins alone
-- are not a signal: the load test and the security tests log in as the gateway directly.
SELECT
  (SELECT MAX(call_ts) FROM pp_ai.ai_tool_calls
    WHERE call_ts >= %(now)s - INTERVAL 1 DAY AND call_ts <= %(now)s) AS calls_newest,
  (SELECT MAX(answer_ts) FROM pp_ai.ai_answers
    WHERE answer_ts >= %(now)s - INTERVAL 1 DAY AND answer_ts <= %(now)s
      AND tool_calls > 0) AS answers_newest;
