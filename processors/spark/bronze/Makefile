# processors/spark/bronze — targets from docs/component-contract.md (CI calls `make -C <dir> <target>`).
#
#   make lint              ruff (lint + format check), mypy and flake8 complexity plugins
#   make test-unit         unit tests: no database, no S3, no Docker, no JVM
#   make test-integration  real PostgreSQL / MySQL / S3 (TEST_PG_*, TEST_MYSQL_*, TEST_S3_ENDPOINT)
#   make image             docker image $(IMAGE)
#   make test-image        end-to-end runs of the built image (needs the same services)
#   make clean
#
# VENV and JARS_DIR can point outside the folder, e.g. VENV=/tmp/sb-venv JARS_DIR=/tmp/sb-jars.

IMAGE_NAME        := spark-bronze
IMAGE_REGISTRY    ?=
IMAGE_TAG         ?= dev
DOCKER_BUILD_ARGS ?=
# Optional CA bundle for a TLS-intercepting proxy, passed to the build as a BuildKit secret.
BUILD_CA          ?=
IMAGE             := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/,)$(IMAGE_NAME):$(IMAGE_TAG)

PYTHON            ?= python3.12
VENV              ?= .venv
JARS_DIR          ?= .jars
PY                := $(VENV)/bin/python
PYTEST_ARGS       ?= -q -p no:cacheprovider
FLAKE8            := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8
export RUFF_CACHE_DIR ?= $(VENV)/.ruff_cache
export MYPY_CACHE_DIR ?= $(VENV)/.mypy_cache

.PHONY: help venv jars lint test-unit test-integration image test-image clean

help:
	@sed -n '3,9p' Makefile

venv: $(VENV)/.installed

$(VENV)/.installed: requirements.txt requirements-dev.txt
	@if command -v uv >/dev/null 2>&1; then \
		uv venv --quiet --allow-existing --python $(PYTHON) $(VENV) && \
		uv pip install --quiet --python $(PY) -r requirements-dev.txt; \
	else \
		$(PYTHON) -m venv $(VENV) && $(PY) -m pip install --quiet -r requirements-dev.txt; \
	fi
	@touch $@

jars: $(JARS_DIR)/.fetched

$(JARS_DIR)/.fetched: jars.lock scripts/fetch_jars.py
	python3 scripts/fetch_jars.py --lock jars.lock --dest $(JARS_DIR)
	@touch $@

lint: venv
	$(VENV)/bin/ruff check src tests scripts
	$(VENV)/bin/ruff format --check src tests scripts
	$(VENV)/bin/mypy
	$(FLAKE8) src tests scripts

test-unit: venv  ## no database, no S3, no Docker, no JVM
	$(PY) -m pytest $(PYTEST_ARGS) tests/unit

test-integration: venv jars  ## services from TEST_PG_* / TEST_MYSQL_* / TEST_S3_ENDPOINT (unset: own moto)
	SPARK_BRONZE_JARS=$(abspath $(JARS_DIR)) $(PY) -m pytest $(PYTEST_ARGS) -m "integration and not docker" tests/integration

image:
	docker build $(if $(BUILD_CA),--secret id=ca$(,)src=$(BUILD_CA),) $(DOCKER_BUILD_ARGS) -t $(IMAGE) .

test-image: venv  ## runs $(IMAGE) (build it first with `make image`)
	SPARK_BRONZE_IMAGE=$(IMAGE) $(PY) -m pytest $(PYTEST_ARGS) -m docker tests/integration

clean:
	rm -rf .venv .jars .pytest_cache .mypy_cache .ruff_cache build dist lake src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

, := ,
