# e2e/observability — targets from docs/component-contract.md (CI calls `make -C e2e/observability <target>`).
#
#   make lint              ruff + flake8 (complexity plugins) + mypy + shellcheck
#   make test-unit         the checks on fake answers, and that they still match the charts and the pipeline
#   make test-integration  kind cluster: CDC, Airflow and the observability chart; breaks and repairs them (Docker, ~10 GB RAM)
UV     := uv run --quiet --frozen --all-groups
FLAKE8 := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: lint test-unit test-integration image clean

lint:
	$(UV) ruff check src tests
	$(UV) ruff format --check src tests
	$(FLAKE8) src tests
	$(UV) mypy src
	$(UV) shellcheck --external-sources --source-path=../.. scripts/*.sh

test-unit:  ## no cluster, no Docker, no network
	$(UV) pytest -q -p no:cacheprovider tests/unit

test-integration:
	@$(MAKE) --no-print-directory -C ../../k8s tools deps
	@scripts/kind-observability-e2e.sh

image:
	@echo "nothing to do: the test builds the images of the components it runs"

clean:
	rm -rf .venv .mypy_cache .ruff_cache dist build
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
