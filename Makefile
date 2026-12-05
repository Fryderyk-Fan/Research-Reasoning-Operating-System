# ResearchOS developer entrypoints.
# On machines without `make`, every target maps 1:1 to a scripts/*.py command
# (see docs/deployment.md §"Without make").

PY ?= python
PIP ?= $(PY) -m pip

.PHONY: bootstrap dev-up dev-down db-migrate db-revision test test-unit test-integration \
        test-contracts test-e2e test-security eval-smoke eval-full web-install web-build \
        web-test lint reindex backup seed-demo demo-workflow

bootstrap:            ## Create venv, install backend+frontend deps
	$(PY) scripts/bootstrap.py

dev-up:               ## Start postgres (+optional qdrant/mlflow) via docker compose
	docker compose up -d postgres

dev-down:
	docker compose down

db-migrate:
	$(PY) scripts/migrate.py upgrade

db-revision:
	$(PY) scripts/migrate.py revision --autogenerate

test: test-unit test-integration test-contracts

test-unit:
	$(PY) -m pytest tests/unit -q

test-integration:
	$(PY) -m pytest tests/integration -q

test-contracts:
	$(PY) -m pytest tests/contracts -q

test-e2e:
	$(PY) -m pytest tests/e2e -q

test-security:
	$(PY) -m pytest tests/security -q

eval-smoke:
	$(PY) -m evals.run --suite smoke

eval-full:
	$(PY) -m evals.run --suite full

web-install:
	npm install

web-build:
	npm run build --workspace apps/web

web-test:
	npm run test --workspace apps/web

lint:
	$(PY) -m ruff check packages services tests evals scripts

reindex:
	$(PY) scripts/reindex.py

backup:
	$(PY) scripts/backup.py

seed-demo:
	$(PY) scripts/seed_demo_data.py

demo-workflow:
	$(PY) scripts/demo_workflow.py
