-- AI call log: Redpanda topic pp.ai_answers -> pp_ai.ai_answers (card 4.2), one job per file.
-- Runs as pp_loader, never root.
-- Created by scripts/ai_log_start.sh (CREATE ROUTINE LOAD cannot be re-run, so make schema skips it).
-- The JSON keys are the column names (mcp_server/events.py writes them; tests/test_events.py
-- checks they match sql/13_ai_log.sql), so no jsonpaths are needed.
-- strict_mode: a value that does not fit its column is an error row, not a silent NULL.
-- max_error_number 0: the log is evidence, so one bad event pauses the job loudly (make ai-log-check
-- and SHOW ROUTINE LOAD show it) instead of being skipped.

CREATE ROUTINE LOAD pp_ai.pp_ai_answers_stream ON ai_answers
PROPERTIES (
    "format" = "json",
    "timezone" = "UTC",
    "strict_mode" = "true",
    "max_batch_interval" = "5",
    "max_error_number" = "0"
)
FROM KAFKA (
    "kafka_broker_list" = "redpanda:9092",
    "kafka_topic" = "pp.ai_answers",
    "property.group.id" = "pp_starrocks_ai_answers",
    "property.kafka_default_offsets" = "OFFSET_BEGINNING"
);
