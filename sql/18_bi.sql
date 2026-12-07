-- Superset dashboards (card 9.3): the role of the dashboard builder. Safe to re-run.
-- Superset logs in as pp_bi, which holds no role and no SELECT: only IMPERSONATE on named users
-- (scripts/create_users.py). With "impersonate logged in user" on, Superset starts every query
-- with EXECUTE AS "<superset username>" WITH NO REVERT (superset/db_engine_specs/starrocks.py,
-- 6.1.0), so the person's own role and the secure views decide the rows. Spike on 4.1.8, Dec 7:
-- pp_bi alone reads nothing; as agent_0054 it gets her rows and the finance view is refused; as
-- finance_demo it gets pp_finance and the agent views are refused; an agent without a grant is
-- refused ("need IMPERSONATE on USER").
--
-- pp_bi_admin is the StarRocks user behind Superset's admin login, used to build dashboards and
-- read column lists. It gets the finance views, and the agent views, which filter by
-- current_user() against dim_agent and so return no rows for a user who is not an agent.
--
-- Superset connects with the schema set (default_catalog.pp_secure), and StarRocks lets a user use
-- a database only with some privilege in it ("need ANY privilege on DATABASE pp_secure", found
-- Dec 7). pp_bi gets the smallest one: a view with one constant and no data.
-- (Granted to pp_bi in scripts/create_users.py, which runs after this file creates the view.)
CREATE OR REPLACE VIEW pp_secure.sv_bi_connect SECURITY NONE AS SELECT 1 AS ok;

CREATE ROLE IF NOT EXISTS pp_bi_modeler;
GRANT pp_finance TO ROLE pp_bi_modeler;
GRANT SELECT ON VIEW pp_secure.sv_my_merchants TO ROLE pp_bi_modeler;
GRANT SELECT ON VIEW pp_secure.sv_my_transactions TO ROLE pp_bi_modeler;
GRANT SELECT ON VIEW pp_secure.sv_my_recent_transactions TO ROLE pp_bi_modeler;
GRANT SELECT ON VIEW pp_secure.sv_my_earnings TO ROLE pp_bi_modeler;
