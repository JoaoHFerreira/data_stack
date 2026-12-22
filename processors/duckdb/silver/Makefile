# processors/duckdb/silver — targets from docs/component-contract.md
IMAGE_NAME        := duckdb-silver
IMAGE_REGISTRY    ?=
IMAGE_TAG         ?= dev
DOCKER_BUILD_ARGS ?=
IMAGE             := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/,)$(IMAGE_NAME):$(IMAGE_TAG)
UV                := uv run --quiet --all-groups
PYTEST_ARGS       ?= -q -p no:cacheprovider
FLAKE8            := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: lint test-unit test-integration test-image image smoke clean

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(UV) mypy src
	$(FLAKE8) src tests

test-unit:  ## no S3, no Docker, no network: every step and rule on small local data
	$(UV) pytest $(PYTEST_ARGS) tests/unit

test-integration:  ## S3 from TEST_S3_ENDPOINT, else a moto server on port 9104; Docker test runs if the image exists
	SILVER_IMAGE=$(IMAGE) $(UV) pytest $(PYTEST_ARGS) tests/integration

test-image:  ## run $(IMAGE) end to end (build it first with `make image`); a missing image fails
	REQUIRE_IMAGE=1 SILVER_IMAGE=$(IMAGE) $(UV) pytest $(PYTEST_ARGS) -m docker tests/integration

image:
	docker build $(DOCKER_BUILD_ARGS) -t $(IMAGE) .

smoke:  ## the image starts and answers
	docker run --rm $(IMAGE) --version

clean:
	rm -rf .venv .pytest_cache .mypy_cache .ruff_cache out lake dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
