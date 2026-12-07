-- Failed MV refreshes in the week.
SELECT TASK_NAME, COUNT(*) AS n, MAX(CREATE_TIME) AS last_failed, ANY_VALUE(ERROR_MESSAGE) AS error_message
FROM information_schema.task_runs
WHERE STATE = 'FAILED' AND CREATE_TIME >= %(start)s
GROUP BY TASK_NAME;
