# analytics — targets from docs/component-contract.md (CI calls `make -C analytics <target>`).
#
#   make lint              ruff + flake8 (complexity plugins) + mypy
#   make test-unit         the jobs without Trino, and that the chart runs these files
#   make test-integration  the jobs against Trino in Docker, with the configuration of the chart (~1.5 GB RAM)
UV     := uv run --quiet --frozen --all-groups
PYTEST := $(UV) pytest -q -p no:cacheprovider
FLAKE8 := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: lint test-unit test-integration image clean

lint:
	$(UV) ruff check jobs tests
	$(UV) ruff format --check jobs tests
	$(FLAKE8) jobs tests
	$(UV) mypy jobs

test-unit:  ## no Docker, no network
	$(PYTEST) tests/unit

test-integration:  ## S3 from TEST_S3_ENDPOINT, else a moto server
	$(PYTEST) tests/integration

image:
	@echo "nothing to do: the charts run these files in a plain Python image"

clean:
	rm -rf .venv .mypy_cache .ruff_cache .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
