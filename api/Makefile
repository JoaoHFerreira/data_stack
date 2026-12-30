# api — targets from docs/component-contract.md (CI calls `make -C api <target>`).
#
#   make serve             the API on http://localhost:8200, only for this computer; README.md has the settings
#   make check-apis        the mistakes in analytics/apis, and what an application of SINCE would lose
#   make lint              ruff + flake8 (complexity plugins) + mypy
#   make test-unit         check-apis, then the address, the files and the answers without a query engine
#   make test-integration  API, portal and dashboard give the same numbers, on Trino and DuckDB (Docker, ~3 GB RAM)
UV     := uv run --quiet --frozen --all-groups
PYTEST := $(UV) pytest -q -p no:cacheprovider
FLAKE8 := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8
# In CI, HEAD is a merge into main: its first parent is main without the change.
SINCE  ?= $(if $(GITHUB_ACTIONS),HEAD^1,origin/main)

.PHONY: serve check-apis lint test-unit test-integration image clean

serve:
	$(UV) data-api

check-apis:  ## it fails when it cannot read SINCE
	@$(UV) check-apis --since '$(SINCE)'

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(FLAKE8) src tests
	$(UV) mypy

test-unit: check-apis  ## no Docker, no network
	$(PYTEST) tests/unit

test-integration:  ## Docker
	uv sync --quiet --frozen --directory ../portal/server
	$(PYTEST) tests/integration

image:
	@echo "nothing to do: without keys the API stays on its own computer"

clean:
	rm -rf .venv .mypy_cache .ruff_cache .pytest_cache dist
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
