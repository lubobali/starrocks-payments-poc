-- Open security alerts by rule and verdict (card 6.1).
SELECT rule_id, verdict, COUNT(*) AS n FROM pp_watch.v_open_alerts GROUP BY rule_id, verdict;
