# lineage — targets from docs/component-contract.md (CI calls `make -C lineage <target>`).
#
#   make lint              ruff + flake8 (complexity plugins) + mypy
#   make test-unit         column lineage, events against the OpenLineage schemas, tracing on small files
#   make test-integration  runs duckdb-bronze and duckdb-silver on local files and checks the answers
#                          against what the engines wrote (their environments are created by uv), and asks
#                          a Trino that it starts in Docker about the SQL of cards
UV     := uv run --quiet --frozen --all-groups
FLAKE8 := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: lint test-unit test-integration image clean

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(FLAKE8) src tests
	$(UV) mypy src

test-unit:  ## no engine, no Docker, no network
	$(UV) pytest -q -p no:cacheprovider tests/unit

test-integration:  ## Docker, or LINEAGE_TRINO_URL: a Trino that runs already
	tests/integration/run.sh

image:
	@echo "nothing to do: a command line tool, not a container"

clean:
	rm -rf .venv .pytest_cache .mypy_cache .ruff_cache dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
