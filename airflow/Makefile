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
PY_SRC          := airflow/dags airflow/jobs airflow/pipeline_check airflow/check_pipelines.py airflow/test_waiting.py tests/dag_factory tests/pipeline_check
FILE            ?=

.PHONY: lint check-pipelines test-unit test-integration test-compose test-waiting image clean airflow-venv

lint:  ## ruff + flake8 (docs/code-style.md) on the factory, the jobs and the tests, compose syntax
	cd $(ROOT) && $(RUFF) check $(PY_SRC)
	cd $(ROOT) && $(RUFF) format --check $(PY_SRC)
	cd $(ROOT) && $(FLAKE8) $(PY_SRC)
	docker compose -f docker-compose.yml config --quiet

check-pipelines:  ## what is wrong with the pipelines, or with FILE=dags/domains/<domain>/<pipeline>.yaml: jobs, images, accounts, passwords
	@uv run --quiet --project $(ROOT) check_pipelines.py $(FILE)

test-unit: check-pipelines  ## YAML validation; plus DAG building when the Airflow venv exists (make airflow-venv)
	cd $(ROOT) && uv run --quiet pytest $(PYTEST_ARGS) tests/dag_factory tests/pipeline_check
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

test-integration: test-compose test-waiting  ## also parse the DAGs inside the real Airflow image; fails on any import error
	docker run --rm -v "$(CURDIR)/dags:/opt/airflow/dags:ro" -e AIRFLOW__CORE__LOAD_EXAMPLES=False $(AIRFLOW_IMAGE) bash -c '\
		airflow db migrate >/dev/null 2>&1 && airflow dags list && \
		errors=$$(airflow dags list-import-errors -o json 2>/dev/null) && echo "import errors: $$errors" && \
		test "$$errors" = "[]" -o "$$errors" = "No data found"'

# The stack of docker-compose.yml on an empty database: init, web page and scheduler healthy, nothing
# written to the checkout or home directory, the kubeconfig found, init failing without a database.
test-compose:
	./test_compose.sh

# A real scheduler runs one pipeline, with programs in place of the pods, and starts those that wait for its tables.
test-waiting:
	docker run --rm -v "$(CURDIR):/repository/airflow:ro" --entrypoint python $(AIRFLOW_IMAGE) /repository/airflow/test_waiting.py

image:
	@echo "nothing to do: Airflow runs the official $(AIRFLOW_IMAGE) image; DAGs are mounted (compose) or synced (k8s)"

clean:
	find dags pipeline_check $(ROOT)/tests/dag_factory $(ROOT)/tests/pipeline_check -name __pycache__ -type d -prune -exec rm -rf {} +
