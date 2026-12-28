# quality — targets from docs/component-contract.md (CI calls `make -C quality <target>`).
#
#   make check             every check on a lake; LAKE_SILVER_URI and AWS_... say which one (README.md)
#   make lint              ruff + flake8 (complexity plugins) + mypy
#   make test-unit         the checks against the table definitions and the applier jobs
#   make test-integration  the checks on Delta tables that cdc-applier wrote, on a MinIO in Docker (~1 GB RAM)
UV     := uv run --quiet --frozen --all-groups
PYTEST := $(UV) pytest -q -p no:cacheprovider
FLAKE8 := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: check lint test-unit test-integration image clean

# No way to choose some of them: dbt says "nothing to do" and is content when a name is wrong.
check:  ## exit code 1 when an error was found or a table could not be read
	$(UV) dbt test --project-dir . --profiles-dir .

lint:
	$(UV) ruff check tests
	$(UV) ruff format --check tests
	$(FLAKE8) tests
	$(UV) mypy

test-unit:  ## no Docker, no network
	$(PYTEST) tests/unit

test-integration:  ## Docker
	$(PYTEST) tests/integration

image:
	@echo "nothing to do: a trial that runs from this folder; no pipeline runs it yet"

clean:
	rm -rf .venv .mypy_cache .ruff_cache .pytest_cache target logs
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
