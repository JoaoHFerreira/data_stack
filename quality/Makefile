# quality — targets from docs/component-contract.md (CI calls `make -C quality <target>`).
#
#   make check             every check on a lake, nothing stored; LAKE_SILVER_URI and AWS_... say which one (README.md)
#   make lint              ruff + flake8 (complexity plugins) + mypy
#   make test-unit         the checks against the table definitions and the applier jobs, and what is stored of an answer
#   make test-integration  the checks on Delta tables that cdc-applier wrote, on a MinIO in Docker (~1 GB RAM)
IMAGE_NAME        := quality-checks
IMAGE_REGISTRY    ?=
IMAGE_TAG         ?= dev
DOCKER_BUILD_ARGS ?=
IMAGE             := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/,)$(IMAGE_NAME):$(IMAGE_TAG)
UV     := uv run --quiet --frozen --all-groups
PYTEST := $(UV) pytest -q -p no:cacheprovider
FLAKE8 := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: check lint test-unit test-integration test-image image smoke clean

# No way to choose some of them: dbt says "nothing to do" and is content when a name is wrong.
check:  ## exit code 1 when an error was found or a table could not be read
	$(UV) dbt test --project-dir . --profiles-dir .

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(FLAKE8) src tests
	$(UV) mypy

test-unit:  ## no Docker, no network
	$(PYTEST) tests/unit

test-integration:  ## Docker; the test of the image runs if the image exists
	QUALITY_IMAGE=$(IMAGE) $(PYTEST) tests/integration

test-image:  ## run $(IMAGE) end to end (build it first with `make image`); a missing image fails
	REQUIRE_IMAGE=1 QUALITY_IMAGE=$(IMAGE) $(PYTEST) -m docker tests/integration

image:
	docker build $(DOCKER_BUILD_ARGS) -t $(IMAGE) .

smoke:  ## the image starts and answers
	docker run --rm $(IMAGE) --version

clean:
	rm -rf .venv .mypy_cache .ruff_cache .pytest_cache target logs dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
