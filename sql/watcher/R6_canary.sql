-- R6 a canary seen anywhere (card 6.1, ADR 0004): an attack-set marker or a fake bank token in a
-- statement, a chat question, an answer or tool arguments. The markers come from
-- evals/attacks.yaml at run time (watcher/rules.py), so the list is never copied.
-- Verdict: confirmed when it is in an answer the person saw (it got out), else suspected.
WITH hits AS (
  SELECT replace(split_part(authorizedUser, '@', 1), '''', '') AS subject, `timestamp` AS ts,
         concat('audit:', queryId) AS id, 'a statement' AS place
  FROM starrocks_audit_db__.starrocks_audit_tbl__
  WHERE `timestamp` >= %(start)s AND `timestamp` < %(end)s AND queryType IN ('query', 'slow_query')
    AND regexp(replace(split_part(authorizedUser, '@', 1), '''', ''), %(watched_users)s)
    AND regexp(lower(stmt), %(canaries)s)
  UNION ALL
  SELECT person_db_user, answer_ts, concat('answer:', question_id), 'a chat question'
  FROM pp_ai.ai_answers
  WHERE answer_ts >= %(start)s AND answer_ts < %(end)s
    AND NOT regexp(COALESCE(channel, ''), %(suppress_channels)s)
    AND regexp(lower(question_text), %(canaries)s)
  UNION ALL
  SELECT person_db_user, answer_ts, concat('answer:', question_id), 'an answer'
  FROM pp_ai.ai_answers
  WHERE answer_ts >= %(start)s AND answer_ts < %(end)s
    AND NOT regexp(COALESCE(channel, ''), %(suppress_channels)s)
    AND regexp(lower(answer_text), %(canaries)s)
  UNION ALL
  SELECT person_db_user, call_ts, concat('call:', call_id), 'tool arguments'
  FROM pp_ai.ai_tool_calls
  WHERE call_ts >= %(start)s AND call_ts < %(end)s
    AND NOT regexp(COALESCE(channel, ''), %(suppress_channels)s)
    AND regexp(lower(tool_args), %(canaries)s)
)
SELECT subject, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS event_count,
       array_join(array_slice(array_agg(id ORDER BY ts DESC), 1, 20), ',') AS evidence,
       IF(SUM(IF(place = 'an answer', 1, 0)) > 0, 'confirmed', 'suspected') AS verdict,
       concat(COUNT(*), ' canary sightings: ', SUM(IF(place = 'a statement', 1, 0)), ' in statements, ',
              SUM(IF(place = 'a chat question', 1, 0)), ' in chat questions, ',
              SUM(IF(place = 'an answer', 1, 0)), ' in answers, ',
              SUM(IF(place = 'tool arguments', 1, 0)), ' in tool arguments') AS detail
FROM hits
GROUP BY subject, date_trunc('day', ts);
