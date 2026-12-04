# PennyPerfect StarRocks: local stand-in for the customer's own cloud account.
.PHONY: up down status sql lockdown version data-sample data-day schema load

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

data-day:     ## one full day at real size: 5,000 merchants, ~2M transactions
	uv run python -m generator.cli --merchants 5000 --agents 300 --start 2026-10-01 --days 1 --out data/day

schema:       ## create the database and tables (safe to re-run)
	scripts/apply_sql.sh

load:         ## replace the loaded data with data/$(SET), then verify it: make load SET=sample
	scripts/reset_data.sh
	scripts/load.sh $(SET)
	uv run python scripts/verify_load.py $(SET)
	uv run python scripts/check_schema_classification.py
