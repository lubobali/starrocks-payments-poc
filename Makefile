# PennyPerfect StarRocks: local stand-in for the customer's own cloud account.
.PHONY: up down status sql lockdown version

up:        ## start StarRocks and wait until FE and BE are alive
	docker compose up -d
	scripts/wait_healthy.sh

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
