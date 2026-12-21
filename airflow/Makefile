# airflow/ — targets from docs/component-contract.md
ROOT            := $(abspath ..)
AIRFLOW_VERSION ?= 2.11.0
AIRFLOW_PYTHON  ?= 3.12
AIRFLOW_IMAGE   ?= apache/airflow:$(AIRFLOW_VERSION)
AIRFLOW_VENV    ?= $(ROOT)/.venv-airflow
CONSTRAINTS     := https://raw.githubusercontent.com/apache/airflow/constraints-$(AIRFLOW_VERSION)/constraints-$(AIRFLOW_PYTHON).txt
PYTEST_ARGS     ?= -q -p no:cacheprovider

.PHONY: lint test-unit test-integration image clean airflow-venv

lint:  ## ruff on the factory and the tests, compose syntax
	cd $(ROOT) && uv run --quiet --with ruff ruff check airflow/dags tests/dag_factory
	cd $(ROOT) && uv run --quiet --with ruff ruff format --check airflow/dags tests/dag_factory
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

test-integration:  ## parse the DAGs inside the real Airflow image; fails on any import error
	docker run --rm -v "$(CURDIR)/dags:/opt/airflow/dags:ro" -e AIRFLOW__CORE__LOAD_EXAMPLES=False $(AIRFLOW_IMAGE) bash -c '\
		airflow db migrate >/dev/null 2>&1 && airflow dags list && \
		errors=$$(airflow dags list-import-errors -o json 2>/dev/null) && echo "import errors: $$errors" && \
		test "$$errors" = "[]" -o "$$errors" = "No data found"'

image:
	@echo "nothing to do: Airflow runs the official $(AIRFLOW_IMAGE) image; DAGs are mounted (compose) or synced (k8s)"

clean:
	find dags $(ROOT)/tests/dag_factory -name __pycache__ -type d -prune -exec rm -rf {} +
