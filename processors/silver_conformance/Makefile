# processors/silver_conformance — targets from docs/component-contract.md (CI calls `make -C <dir> <target>`).
#
#   make lint              ruff + flake8 (complexity plugins) + mypy
#   make test-unit         the comparator itself (canonical text, hash, normalisation, diff, allowances); no engine
#   make test-integration  every case on every selected engine vs the golden files
#                          ENGINES=duckdb,spark,rust (default all); a missing engine is skipped with the reason
#                          CONFORMANCE_RUNNER=local (default: venv entry points / cargo binary) | docker (images)
#   make golden            rewrite golden/ from the reference engine (GOLDEN_ENGINE=duckdb); review the diff!
#   make report            same as test-integration, as a plain table (silver-conformance run)
#
# Engine commands: DUCKDB_SILVER_CMD, SPARK_SILVER_CMD, RUST_SILVER_CMD (see README.md).
IMAGE_NAME        := silver-conformance
UV                := uv run --quiet --all-groups
PYTEST_ARGS       ?= -q -p no:cacheprovider
ENGINES           ?= duckdb,spark,rust
GOLDEN_ENGINE     ?= duckdb
CASES             ?=
FLAKE8            := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8
export ENGINES

.PHONY: lint test-unit test-integration golden report image clean

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(FLAKE8) src tests
	$(UV) mypy src

test-unit:  ## no engine, no Docker, no network
	$(UV) pytest $(PYTEST_ARGS) tests/unit

test-integration:  ## runs the engines (ENGINES=...); skips the ones that are not installed
	$(UV) pytest $(PYTEST_ARGS) -m integration tests/integration

report:
	$(UV) silver-conformance run --engines $(ENGINES) $(foreach c,$(CASES),--case $(c))

golden:
	$(UV) silver-conformance golden --engine $(GOLDEN_ENGINE) $(foreach c,$(CASES),--case $(c))

image:
	@echo "nothing to do (the suite runs the engines' images: CONFORMANCE_RUNNER=docker)"

clean:
	rm -rf .venv .pytest_cache .mypy_cache .ruff_cache dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
