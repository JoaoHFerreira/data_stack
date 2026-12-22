# oltp_simulator -- targets per docs/component-contract.md
# Python env: uv. Override the venv location with UV_PROJECT_ENVIRONMENT=/path.

IMAGE_NAME      := oltp-simulator
IMAGE_REGISTRY  ?=
IMAGE_TAG       ?= dev
IMAGE_REF       := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/$(IMAGE_NAME):$(IMAGE_TAG),$(IMAGE_NAME):$(IMAGE_TAG))
DOCKER_BUILD_ARGS ?=

UV ?= uv
RUN := $(UV) run --frozen
FLAKE8 := $(UV) tool run --from flake8==7.1.1 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

# Integration test services (defaults = local development values)
export TEST_PG_HOST     ?= localhost
export TEST_PG_PORT     ?= 5432
export TEST_PG_USER     ?= test
export TEST_PG_PASSWORD ?= test
export TEST_MYSQL_HOST     ?= 127.0.0.1
export TEST_MYSQL_PORT     ?= 3306
export TEST_MYSQL_USER     ?= test
export TEST_MYSQL_PASSWORD ?= test

.PHONY: help sync lint format test-unit test-integration test image test-image clean

help:
	@echo "targets: sync lint format test-unit test-integration test image clean"

sync:
	$(UV) sync --frozen

lint: sync
	$(RUN) ruff format --check src tests
	$(RUN) ruff check src tests
	$(FLAKE8) src tests
	$(RUN) mypy

format: sync
	$(RUN) ruff format src tests
	$(RUN) ruff check --fix src tests

test-unit: sync
	$(RUN) pytest tests/unit

test-integration: sync
	$(RUN) pytest tests/integration

test: test-unit test-integration

image:
	docker build $(DOCKER_BUILD_ARGS) -t $(IMAGE_REF) .
	@echo "built $(IMAGE_REF)"

test-image:
	@echo "nothing to do: the image has no test of its own (the kind tests of k8s/ and e2e/ run it)"

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
