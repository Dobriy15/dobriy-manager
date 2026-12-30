COMPOSE ?= docker compose
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
PG_URL ?= sqlite+aiosqlite:///data/test.db

.PHONY: help dev run env up down ps logs migrate backup restore lint format test dashboards

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

dev: ## Create .venv and install dependencies for local runs
	python3 -m venv .venv
	.venv/bin/pip install -q -r requirements.txt -r requirements-dev.txt

run: ## Run the bot locally on SQLite, needs BOT_TOKEN in .env
	$(PYTHON) -m dobriy.migrate
	METRICS_PORT=0 $(PYTHON) -m dobriy

env: ## Create .env with generated secrets
	python3 scripts/gen_env.py

up: ## Start the whole stack
	$(COMPOSE) up -d --build --remove-orphans

down: ## Stop the stack, keep data
	$(COMPOSE) down

ps: ## Show service status
	$(COMPOSE) ps

logs: ## Follow bot logs
	$(COMPOSE) logs -f --tail 200 bot

migrate: ## Apply database migrations
	$(COMPOSE) run --rm migrate

backup: ## Run the backup DAG now
	$(COMPOSE) exec airflow-scheduler airflow dags trigger db_backup

restore: ## Restore a dump: make restore FILE=backups/dobriy-....dump
	@test -n "$(FILE)" || { echo "FILE is required"; exit 1; }
	$(COMPOSE) stop bot
	$(COMPOSE) exec -T db pg_restore --clean --if-exists --no-owner -U dobriy -d dobriy < $(FILE)
	$(COMPOSE) start bot

lint: ## Lint and check formatting
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

format: ## Fix lint issues and format
	$(PYTHON) -m ruff check --fix .
	$(PYTHON) -m ruff format .

test: ## Run end-to-end tests, PG_URL selects the database
	$(PYTHON) tests/test_dobriy.py "$(PG_URL)"

dashboards: ## Regenerate Grafana dashboards
	$(PYTHON) infra/grafana/build_dashboards.py
