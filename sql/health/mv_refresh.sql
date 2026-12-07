-- MV refresh state and schedule. Visible to pp_health through REFRESH on the MV (sql/17_health.sql).
SELECT m.TABLE_SCHEMA, m.TABLE_NAME, m.IS_ACTIVE, m.INACTIVE_REASON, m.LAST_REFRESH_STATE,
       m.LAST_REFRESH_FINISHED_TIME, m.LAST_REFRESH_ERROR_MESSAGE, t.SCHEDULE
FROM information_schema.materialized_views m
LEFT JOIN information_schema.tasks t ON t.TASK_NAME = m.TASK_NAME;
