PY ?= python

.PHONY: bootstrap db-up db-down migrate test test-unit test-integration \
        test-contracts test-e2e test-security eval-smoke eval-full lint demo

bootstrap:
	$(PY) scripts/bootstrap.py

db-up:
	bash scripts/dev_db.sh start

db-down:
	bash scripts/dev_db.sh stop

migrate:
	$(PY) -m cli.main migrate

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

lint:
	$(PY) -m ruff check packages tests evals scripts

demo:
	$(PY) -m cli.main demo
