-- Claude cost per sales agent, from our own answers log (card 8.2). The Claude usage API groups
-- only by key or workspace, so cost per person has to come from here.
-- Prices: Claude Sonnet 5.5, $ per million tokens: input 2, output 10, cache read 0.10, 5-minute
-- cache write 2.50 (public price, Dec 2026). DECIMAL math, no float.
-- Run as the auditor: SR_USER=security_auditor_demo scripts/sr_sql.sh < sql/reports/ai_cost_by_agent.sql
SELECT
  person_db_user AS agent,
  COUNT(*) AS questions,
  SUM(input_tokens) AS input_tokens,
  SUM(output_tokens) AS output_tokens,
  SUM(cache_read_tokens) AS cache_read_tokens,
  SUM(cache_write_tokens) AS cache_write_tokens,
  CAST((SUM(input_tokens) * 2.00 + SUM(output_tokens) * 10.00 + SUM(cache_read_tokens) * 0.10
        + SUM(cache_write_tokens) * 2.50) / 1000000 AS DECIMAL(12, 4)) AS usd
FROM pp_ai.ai_answers
WHERE model = 'claude-sonnet-5-5'
  AND channel IN ('cli', 'demo', 'eval')
  AND answer_ts >= UTC_TIMESTAMP() - INTERVAL 30 DAY
  AND input_tokens > 0  -- the load test's stub model spends no tokens
GROUP BY person_db_user
ORDER BY usd DESC
LIMIT 20;
