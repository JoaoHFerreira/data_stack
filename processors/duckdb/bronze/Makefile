# processors/duckdb/bronze — targets from docs/component-contract.md
IMAGE_NAME        := duckdb-bronze
IMAGE_REGISTRY    ?=
IMAGE_TAG         ?= dev
DOCKER_BUILD_ARGS ?=
IMAGE             := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/,)$(IMAGE_NAME):$(IMAGE_TAG)
UV                := uv run --quiet --all-groups
PYTEST_ARGS       ?= -q -p no:cacheprovider
FLAKE8            := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: lint test-unit test-integration image test-image image-present smoke clean

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(UV) mypy src
	$(FLAKE8) src tests

test-unit:  ## no database, no S3, no Docker
	$(UV) pytest $(PYTEST_ARGS) tests/unit

test-integration:  ## Postgres/MySQL from TEST_PG_* / TEST_MYSQL_*; S3 from TEST_S3_ENDPOINT or a local moto; Docker tests run if the image exists
	BRONZE_IMAGE=$(IMAGE) $(UV) pytest $(PYTEST_ARGS) tests/integration

image:
	docker build $(DOCKER_BUILD_ARGS) -t $(IMAGE) .

test-image: image-present smoke  ## run $(IMAGE) on the same services (build it first with `make image`); a missing image fails
	REQUIRE_IMAGE=1 BRONZE_IMAGE=$(IMAGE) $(UV) pytest $(PYTEST_ARGS) -m docker tests/integration

image-present:
	@docker image inspect $(IMAGE) >/dev/null 2>&1 || { echo "image $(IMAGE) not found: run 'make image' first" >&2; exit 1; }

smoke:  ## the image answers and its extensions load
	docker run --rm --entrypoint duckdb-bronze-extensions $(IMAGE) verify

clean:
	rm -rf .venv .pytest_cache .mypy_cache .ruff_cache .duckdb-extensions out lake dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
