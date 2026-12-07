-- Weekly account health check (card 7.1): the role of the user that runs it. Safe to re-run.
-- It reads what a customer would really send support (metadata, metrics, the audit log): no
-- SELECT on any data table, secure view or MV. Measured on 4.1.8, Dec 7, 2026:
--   * information_schema.routine_load_jobs, be_tablets and tasks need no grant;
--   * information_schema.materialized_views and task_runs show an MV only to a user with a
--     privilege on it. REFRESH is the smallest one that does: SELECT on the MV stays refused
--     (tested). The cost, written down: pp_health could start a refresh of these two MVs;
--   * sys.role_edges / grants_to_users / grants_to_roles need user_admin by default
--     (docs.starrocks.io/docs/sql-reference/sys/grants_to_users/), but SELECT on each can be
--     granted on its own (tested), so the privilege check needs no admin role;
--   * fe_metrics needs OPERATE on SYSTEM: not granted. Metrics come from the FE and BE /metrics
--     endpoints instead, the Prometheus scrape a customer already runs.
CREATE ROLE IF NOT EXISTS pp_health;

-- Activity: who logged in, what failed, what was slow. stmt can hold literals: the shape SQL masks
-- them before anything leaves the database (sql/health/slow_queries.sql).
GRANT SELECT ON TABLE starrocks_audit_db__.starrocks_audit_tbl__ TO ROLE pp_health;
-- The AI path: answer outcomes and who the AI acted for (card 4.2).
GRANT SELECT ON TABLE pp_ai.ai_tool_calls TO ROLE pp_health;
GRANT SELECT ON TABLE pp_ai.ai_answers TO ROLE pp_health;
-- Open security alerts (card 6.1).
GRANT SELECT ON VIEW pp_watch.v_open_alerts TO ROLE pp_health;
-- Who holds which role and privilege (privilege drift).
GRANT SELECT ON TABLE sys.role_edges TO ROLE pp_health;
GRANT SELECT ON TABLE sys.grants_to_users TO ROLE pp_health;
GRANT SELECT ON TABLE sys.grants_to_roles TO ROLE pp_health;
-- MV refresh state (see above: metadata only, SELECT refused).
GRANT REFRESH ON MATERIALIZED VIEW pennyperfect.mv_merchant_month TO ROLE pp_health;
GRANT REFRESH ON MATERIALIZED VIEW pennyperfect.mv_residual_commission TO ROLE pp_health;
