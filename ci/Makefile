# ci/ — CI/CD itself, a component like any other (docs/component-contract.md).
ROOT       := $(abspath ..)
BIN        := $(CURDIR)/.bin
WORKFLOWS  := $(ROOT)/.github/workflows
YAML       := $(ROOT)/.github $(CURDIR)/services $(CURDIR)/yamllint.yaml $(ROOT)/.pre-commit-config.yaml
SHELL_SRC  := $(wildcard scripts/*.sh) $(wildcard ../scripts/*.sh)
UV         := uv run --project $(CURDIR) --frozen --quiet
FLAKE8     := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: tools lint test-unit test-integration image clean act-lint

tools:  ## pinned actionlint + shellcheck into ci/.bin (checksummed)
	@scripts/install-tools.sh actionlint shellcheck

lint: tools  ## actionlint (+shellcheck on run: blocks), shellcheck (ci/scripts, scripts/), yamllint, zizmor, ruff, flake8
	cd $(ROOT) && $(BIN)/actionlint -config-file .github/actionlint.yaml -shellcheck $(BIN)/shellcheck
	$(BIN)/shellcheck -x $(SHELL_SRC)
	$(UV) yamllint -s -c yamllint.yaml $(YAML)
	cd $(ROOT) && $(UV) zizmor --offline --config .github/zizmor.yml .github/workflows .github/actions
	$(UV) ruff check scripts tests
	$(UV) ruff format --check scripts tests
	$(FLAKE8) scripts tests
	$(UV) python -c 'import sys; sys.path.insert(0, "scripts"); import registry; registry.load()'

test-unit:  ## pytest (scripts, registry, workflow policy) + node --test (plan comment)
	$(UV) pytest
	node --test tests/plan-comment.test.js

test-integration:  ## real Docker: test-services.sh up/verify/down on spare ports
	CI_TEST_DOCKER=1 $(UV) pytest -m docker tests/test_test_services_docker.py

image:
	@echo "nothing to do: ci/ has no image"

act-lint:  ## run the ci component's lint job of CI locally with act (needs Docker)
	@scripts/install-tools.sh act
	cd $(ROOT) && $(BIN)/act workflow_dispatch -W .github/workflows/ci.yml -j changes \
	  --input components=ci -P ubuntu-24.04=catthehacker/ubuntu:act-24.04

clean:
	rm -rf .pytest_cache .ruff_cache scripts/__pycache__ tests/__pycache__
