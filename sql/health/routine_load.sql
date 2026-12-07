-- Routine Load jobs, every generation (the check keeps the newest per name). No grant needed.
SELECT NAME, STATE, CREATE_TIME, STATISTICS, OFFSET_LAG, REASONS_OF_STATE_CHANGED
FROM information_schema.routine_load_jobs;
