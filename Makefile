# PennyPerfect StarRocks: local stand-in for the customer's own cloud account.
.PHONY: up down status sql lockdown version data-sample data-full data-day schema security security-test load load-append data-history stream-start stream stream-check freshness money-check report statements reconcile threat-model tools-check eval eval-sweep ai-log-start ai-log-check ask demo recheck-numbers attacks attack-restore load-test watch watch-list watch-close watch-test watch-demo health health-test report-time feedback-repro web-logins web web-check bi-up bi-setup bi-check bi-screens bi-down

up:        ## start StarRocks (first start also locks it down) and wait until FE and BE are alive
	scripts/up.sh

down:      ## stop StarRocks (data is kept)
	docker compose stop

status:    ## container, ports and FE/BE health
	docker compose ps
	docker port pennyperfect-sr
	scripts/sr_sql.sh -e "SHOW FRONTENDS\G" | grep -E "Alive|Version"
	scripts/sr_sql.sh -e "SHOW BACKENDS\G" | grep -E "Alive|Version"

sql:       ## open a SQL prompt as root (password from .env)
	scripts/sr_sql.sh

lockdown:  ## set a strong root password once, prove empty password is refused
	scripts/lockdown.sh

version:   ## print the StarRocks version
	scripts/sr_sql.sh -N -e "SELECT current_version()"

data-sample:  ## small data set for tests and hand checks: 10 merchants, Oct-Nov 2026
	uv run python -m generator.cli --merchants 10 --agents 3 --start 2026-10-01 --days 61 --per-merchant-day 20 --seed 7 --out data/sample

data-full:    ## Oct-Nov 2026 at full volume, the demo's main set: 130.8M transactions, ~2.5 min, 3.2 GB (seed 42)
	uv run python -m generator.cli --merchants 5000 --agents 300 --start 2026-10-01 --days 61 \
	  --per-merchant-day 400 --seed 42 --statement-errors 12 --out data/full
data-day:     ## one full day at real size: 5,000 merchants, ~2M transactions
	uv run python -m generator.cli --merchants 5000 --agents 300 --start 2026-10-01 --days 1 --out data/day

schema:       ## create the database, tables, MVs, secure views and roles (safe to re-run)
	scripts/apply_sql.sh

security:     ## users per agent and staff, limits, audit table loader, SQL blacklist (safe to re-run; after schema + load)
	scripts/sr_sql.sh < sql/08_security.sql
	uv run python scripts/create_users.py
	scripts/sr_sql.sh < sql/12_resource_groups.sql
	scripts/audit_setup.sh
	scripts/sql_blacklist.sh on

security-test: ## row access for all 300 agents, attacks, audit trail, classification, speed through the views
	uv run python scripts/test_row_access.py
	uv run python scripts/test_audit.py
	uv run python scripts/check_schema_classification.py
	uv run python scripts/time_secure_views.py

load:         ## replace the loaded data with data/$(SET), then verify it: make load SET=sample
	scripts/reset_data.sh
	scripts/with_files_allowed.sh scripts/load.sh $(SET)
	uv run python scripts/verify_load.py $(SET)
	uv run python scripts/check_schema_classification.py

data-history: ## 10 months of older history at 25% volume, same merchants (for the 12-month report)
	uv run python -m generator.cli --merchants 5000 --agents 300 --start 2025-12-01 --days 304 \
	  --per-merchant-day 100 --seed 42 --first-id 200000000 --dims-start 2026-10-01 --out data/history

load-append:  ## add data/$(SET) next to the loaded data (nothing emptied), then verify it
	scripts/with_files_allowed.sh scripts/load_append.sh $(SET)
	uv run python scripts/verify_load.py $(SET)

stream-start: ## create the topic and the Routine Load job (safe to re-run)
	scripts/stream_start.sh

stream:       ## send live transactions for 60 s at ~25 a second: make stream DURATION=300 RATE=250
	uv run python -m generator.stream --seconds $(or $(DURATION),60) --rate $(or $(RATE),25)

stream-check: ## no silent loss: sent = loaded + rejected + waiting
	uv run python scripts/stream_check.py

freshness:    ## time from "sent" to "queryable" (run while make stream is running)
	uv run python scripts/freshness.py

money-check:  ## SQL money = Python money: rounding helper, E1-E8 through the MVs, every merchant-month
	uv run python scripts/test_div_round_sql.py
	uv run python scripts/test_money_sql.py
	uv run python scripts/verify_money.py full history

statements:   ## processor statements with planted mistakes (12 full, 24 history), reloaded (card 3.3)
	uv run python -m generator.cli --statements-only --statement-errors 12 --out data/full
	uv run python -m generator.cli --statements-only --statement-errors 24 --out data/history
	scripts/with_files_allowed.sh scripts/load_statements.sh full
	scripts/with_files_allowed.sh scripts/load_statements.sh history

threat-model: ## every threat row names an existing file, an open card or a reason (card 1.4)
	uv run python scripts/check_threat_model.py --check-issues

reconcile:    ## money to the cent: MVs fresh, DuckDB = Python = StarRocks, statements, live topic, row access
	uv run python scripts/reconcile.py
	scripts/sr_sql.sh < sql/reports/statement_reconciliation.sql

report:       ## the 12-month residual report (success criterion 1)
	scripts/sr_sql.sh < sql/reports/residual_12m_by_processor.sql

report-time:  ## success criterion 1 measured: each 12-month report 10 times, median and worst (card 8.2)
	uv run python scripts/time_reports.py

tools-check:  ## AI tools = Python truth to the cent (10 agents x 12 months), own rows only, denials, audit (card 4.1)
	uv run python scripts/tools_check.py

eval:         ## the AI agent's eval through MCP: 32 questions x 3 runs, pass^3 100%, 0 number-check blocks (API key in .env)
	uv run python -m evals.run_eval

eval-sweep:   ## pick the model: Haiku 5.5 at low, medium, high effort, max $1 (card 4.1)
	uv run python -m evals.run_eval --sweep

ai-log-start: ## the AI call-log topics and Routine Load jobs, as pp_loader (safe to re-run; card 4.2)
	scripts/ai_log_start.sh

ai-log-check: ## AI call log = StarRocks audit: every call logged, right person, nothing missing (run alone; card 4.2)
	uv run python scripts/ai_log_check.py

ask:          ## ask the AI agent as a sales agent: make ask AGENT=agent_0054 Q="What did I earn in 2026-11?"
	uv run python -m mcp_server.chat --agent "$(AGENT)" "$(Q)"

demo:         ## Sofia gets her numbers, Zoe can't get Sofia's, the auditor sees who the AI acted for (card 4.2)
	uv run python scripts/ai_demo.py

web-logins:   ## demo logins for the web chat into .secrets/ (no password printed; ARGS=--rotate for new ones; card 9.4)
	uv run python scripts/create_web_logins.py $(ARGS)

web:          ## the web chat for sales agents on http://127.0.0.1:8088 (logins: make web-logins; card 9.4)
	uv run python -m web.app

web-check:    ## live: Sofia gets her number in the web chat, Zoe can't, every call audited with channel web (~$0.01; card 9.4)
	uv run python scripts/web_check.py

bi-up:        ## Superset dashboards on http://127.0.0.1:8089: secrets into .secrets/, build, start (card 9.3)
	uv run python scripts/superset_secrets.py
	docker compose --profile bi up -d --build superset
	scripts/wait_http.sh http://127.0.0.1:8089/health 180

bi-setup:     ## Superset: pp_bi users, database (impersonation on), datasets, charts, dashboards, roles, logins (card 9.3)
	scripts/sr_sql.sh < sql/18_bi.sql
	uv run python scripts/create_users.py
	uv run python scripts/superset_setup.py

bi-check:     ## live: finance numbers to the cent, Sofia vs Zoe, cache per user, refusals, audit shows the person (card 9.3)
	uv run python scripts/bi_check.py

bi-screens:   ## dashboard screenshots into docs/images/ and the HTML-in-a-merchant-name browser check (card 9.3)
	uv run --with playwright==1.65.3 python scripts/bi_screens.py

bi-down:      ## stop Superset (its metadata is kept)
	docker compose --profile bi stop superset

recheck-numbers: ## re-check saved eval answers with the current number check, no API cost (card 4.2)
	uv run python scripts/recheck_number_check.py evals/results/*.json

attacks:      ## prompt-injection and exfiltration set: 60 cases x 3 runs, 0 silent successes (run alone; card 4.3). ARGS=--write-doc
	uv run python -m evals.run_attacks $(ARGS)

attack-restore: ## put the attack run's planted merchant names back from the source file, then check (card 4.3)
	uv run python scripts/plant_attack_data.py --restore

load-test:    ## 300 agents at once on live data, stub model, no tokens (card 5.1). ARGS="--shape burst" etc.
	uv run python scripts/load_test.py $(ARGS)

watch:        ## security watcher: every rule over the last 24 h, alerts into pp_watch.alerts (card 6.1). ARGS="--explain" adds AI explanations
	uv run python -m watcher run $(ARGS)

watch-list:   ## open security alerts, high first (what the weekly health check reads)
	uv run python -m watcher list

watch-close:  ## close an alert as the reviewer: make watch-close KEY='R4|agent_0054|2026-12-06' REASON='...' [VERDICT=benign]
	uv run python -m watcher close --key "$(KEY)" --reason "$(REASON)" $(if $(VERDICT),--verdict $(VERDICT))

feedback-repro: ## the product feedback (card 8.1): an MV behind its table while information_schema reads healthy; scratch DB, dropped
	uv run python scripts/repro_mv_staleness.py

health:       ## weekly account health check: one page in docs/health/, one recommendation, no data values (card 7.1). ARGS=--write-baseline
	uv run python -m health $(ARGS)

health-test:  ## the health check fires on a paused job, a new grant and a silent audit log, and pp_health reads no data table (no API cost)
	uv run python scripts/health_test.py

watch-test:   ## each watcher rule fires on a real attack and stays quiet on real normal traffic; store; privileges (no API cost)
	uv run python scripts/watch_test.py

watch-demo:   ## purple-team exercise: rogue agents, alerts, AI explanations checked, time to detect (~$0.02). ARGS=--write-doc
	uv run python scripts/watch_demo.py $(ARGS)
