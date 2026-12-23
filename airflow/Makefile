# airflow/ — targets from docs/component-contract.md
ROOT            := $(abspath ..)
AIRFLOW_VERSION ?= 2.11.0
AIRFLOW_PYTHON  ?= 3.12
AIRFLOW_IMAGE   ?= apache/airflow:$(AIRFLOW_VERSION)
AIRFLOW_VENV    ?= $(ROOT)/.venv-airflow
CONSTRAINTS     := https://raw.githubusercontent.com/apache/airflow/constraints-$(AIRFLOW_VERSION)/constraints-$(AIRFLOW_PYTHON).txt
PYTEST_ARGS     ?= -q -p no:cacheprovider
RUFF            := uv run --quiet --with ruff ruff
FLAKE8          := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8
PY_SRC          := airflow/dags airflow/jobs tests/dag_factory
COMPOSE_TEST    := docker compose -p airflow-compose-test -f docker-compose.yml -f compose.test.yml

.PHONY: lint test-unit test-integration test-compose image clean airflow-venv

lint:  ## ruff + flake8 (docs/code-style.md) on the factory, the jobs and the tests, compose syntax
	cd $(ROOT) && $(RUFF) check $(PY_SRC)
	cd $(ROOT) && $(RUFF) format --check $(PY_SRC)
	cd $(ROOT) && $(FLAKE8) $(PY_SRC)
	docker compose -f docker-compose.yml config --quiet

test-unit:  ## YAML validation; plus DAG building when the Airflow venv exists (make airflow-venv)
	cd $(ROOT) && uv run --quiet pytest $(PYTEST_ARGS) tests/dag_factory
	@if [ -x "$(AIRFLOW_VENV)/bin/python" ]; then \
		cd $(ROOT) && AIRFLOW_HOME=$$(mktemp -d) AIRFLOW__CORE__LOAD_EXAMPLES=False AIRFLOW__CORE__UNIT_TEST_MODE=True \
		$(AIRFLOW_VENV)/bin/python -m pytest $(PYTEST_ARGS) -W ignore tests/dag_factory; \
	else \
		echo "Airflow venv not found: DAG-building tests were skipped (run 'make airflow-venv')"; \
	fi

airflow-venv:  ## Airflow $(AIRFLOW_VERSION) on Python $(AIRFLOW_PYTHON), as in the image
	uv venv --quiet --python $(AIRFLOW_PYTHON) $(AIRFLOW_VENV)
	VIRTUAL_ENV=$(AIRFLOW_VENV) uv pip install --quiet "apache-airflow==$(AIRFLOW_VERSION)" \
		apache-airflow-providers-cncf-kubernetes apache-airflow-providers-docker pytest -c $(CONSTRAINTS)

test-integration: test-compose  ## also parse the DAGs inside the real Airflow image; fails on any import error
	docker run --rm -v "$(CURDIR)/dags:/opt/airflow/dags:ro" -e AIRFLOW__CORE__LOAD_EXAMPLES=False $(AIRFLOW_IMAGE) bash -c '\
		airflow db migrate >/dev/null 2>&1 && airflow dags list && \
		errors=$$(airflow dags list-import-errors -o json 2>/dev/null) && echo "import errors: $$errors" && \
		test "$$errors" = "[]" -o "$$errors" = "No data found"'

# The stack of docker-compose.yml on an empty database: init, then web page and scheduler healthy
# with the login and the DAGs (the scheduler needs a moment to read them); last, init must fail when it cannot reach the database.
test-compose:
	trap '$(COMPOSE_TEST) down --volumes >/dev/null 2>&1' EXIT; \
	if ! $(COMPOSE_TEST) up --detach --quiet-pull --wait --wait-timeout 180 airflow-webserver airflow-scheduler; then \
		$(COMPOSE_TEST) logs --tail 30 airflow-init airflow-scheduler; exit 1; \
	fi; \
	$(COMPOSE_TEST) exec -T airflow-webserver bash -c '\
		for _ in {1..30}; do \
			curl --fail --silent --user airflow:airflow "http://localhost:8080/api/v1/dags" | grep -q commerce__lake_daily && exit; sleep 2; \
		done; echo "the API does not list commerce__lake_daily"; exit 1' && \
	$(COMPOSE_TEST) exec -T airflow-scheduler airflow dags list && \
	if $(COMPOSE_TEST) run --rm --no-deps -T -e AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=postgresql+psycopg2://airflow:airflow@no-such-host/airflow \
		airflow-init >/dev/null 2>&1; then echo "airflow-init succeeded without a database"; exit 1; fi

image:
	@echo "nothing to do: Airflow runs the official $(AIRFLOW_IMAGE) image; DAGs are mounted (compose) or synced (k8s)"

clean:
	find dags $(ROOT)/tests/dag_factory -name __pycache__ -type d -prune -exec rm -rf {} +
