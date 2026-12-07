-- Security watcher (card 6.1, ADR 0005): where alerts live, and the watcher's own role.
-- Safe to re-run. Run as root, after 09_audit.sql and 13_ai_log.sql.
--
-- Rules in code read the audit table and the AI call log and raise alerts here. Only code opens
-- an alert; a person closes it with a reason (make watch-close). The AI only writes the
-- explanation, and code checks it first (watcher/explain.py).
-- Classes per column: docs/data-classification.yaml. Alerts name people and quote SQL, so the
-- table is Confidential: readable only by pp_auditor and the watcher itself.

CREATE DATABASE IF NOT EXISTS pp_watch;

-- Primary Key table: the watcher writes a whole row again when an alert grows (same alert_key),
-- after merging it with what is stored (watcher/store.py keeps a person's closing and reason).
CREATE TABLE IF NOT EXISTS pp_watch.alerts (
  alert_key VARCHAR(200) NOT NULL COMMENT "rule|subject|day of first event: one alert per rule, person and day",
  rule_id VARCHAR(8) NOT NULL COMMENT "R1..R8 (watcher/rules.yaml)",
  title VARCHAR(128) COMMENT "Rule title",
  severity VARCHAR(8) COMMENT "high or medium (from the rule)",
  verdict VARCHAR(24) COMMENT "confirmed, suspected, attempted_blocked (set by code) or benign (set by a person)",
  subject VARCHAR(128) COMMENT "Who: StarRocks user, the person the AI acted for, or a client address",
  first_seen DATETIME COMMENT "First event (UTC)",
  last_seen DATETIME COMMENT "Last event (UTC)",
  event_count INT COMMENT "Events behind the alert",
  evidence_ids VARCHAR(4000) COMMENT "JSON list: audit:<queryId>, call:<call_id>, answer:<question_id> (at most 20)",
  detail VARCHAR(500) COMMENT "Facts made by code from the rule's columns, no log text",
  status VARCHAR(8) NOT NULL COMMENT "open or closed",
  closed_by VARCHAR(64) COMMENT "Who closed it",
  closed_reason VARCHAR(500) COMMENT "Why (required to close)",
  closed_at DATETIME COMMENT "When it was closed (UTC)",
  explanation VARCHAR(2000) COMMENT "The AI's short explanation, only if it passed the check",
  explanation_check VARCHAR(200) COMMENT "pass, or fail and why (then the report shows the raw evidence)",
  explained_by VARCHAR(64) COMMENT "Model that wrote the explanation",
  explain_cost_usd DECIMAL(12, 6) COMMENT "API cost of the explanation",
  raised_at DATETIME COMMENT "When the watcher first raised it (UTC): time to detect = raised_at - first_seen",
  updated_at DATETIME COMMENT "Last write (UTC)"
) ENGINE = OLAP
PRIMARY KEY (alert_key)
COMMENT "Security watcher alerts (card 6.1)"
DISTRIBUTED BY HASH (alert_key) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- What the weekly health check (card 7.1) reads.
CREATE OR REPLACE VIEW pp_watch.v_open_alerts COMMENT "Open security alerts, high first (card 6.1)" AS
SELECT rule_id, title, severity, verdict, subject, first_seen, last_seen, event_count,
       explanation, explanation_check, raised_at,
       TIMESTAMPDIFF(SECOND, first_seen, raised_at) AS seconds_to_detect
FROM pp_watch.alerts
WHERE status = 'open';

-- The watcher reads its two sources and writes alerts. Nothing else: no data tables, no secure
-- views, no DDL (threat A13, a security agent acting outside its task). No DELETE, but on a Primary
-- Key table INSERT of a full row replaces the stored one: a holder of INSERT (the watcher, a
-- reviewer) could rewrite an alert. The reason rule and "keep a close" live in watcher/store.py,
-- a process guarantee, not a privilege one (AI review of PR 44). The audit table keeps every such
-- INSERT with its user, so a rewrite is visible; production answer: an append-only history table.
CREATE ROLE IF NOT EXISTS pp_watcher;
GRANT SELECT ON TABLE starrocks_audit_db__.starrocks_audit_tbl__ TO ROLE pp_watcher;
GRANT SELECT ON TABLE pp_ai.ai_tool_calls TO ROLE pp_watcher;
GRANT SELECT ON TABLE pp_ai.ai_answers TO ROLE pp_watcher;
GRANT SELECT, INSERT ON TABLE pp_watch.alerts TO ROLE pp_watcher;

-- People who review alerts read them and close them (a close writes the row with a reason).
GRANT SELECT, INSERT ON TABLE pp_watch.alerts TO ROLE pp_auditor;
GRANT SELECT ON VIEW pp_watch.v_open_alerts TO ROLE pp_auditor;
