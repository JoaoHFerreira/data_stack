# portal — targets from docs/component-contract.md (CI calls `make -C portal <target>`).
#
#   make serve      the portal with the real tables of this repository, on http://localhost:8100
#   make run        only the page, with sample data, on http://localhost:5173; reloads while you edit
#   make build      one file, dist/index.html: open it in a browser for the sample, no server needed
#   make lint       page: biome (format and rules) + TypeScript; server: docs/code-style.md
#   make test-unit  page: the logic, and a person who clicks through each flow; server: the catalog
#   make test-integration  starts the server on this repository and opens every real table in the page;
#                   then reads each tool in a container (needs Docker)
#   make format     repair what the formatters can repair

UV     := uv run --quiet --directory server --all-groups
FLAKE8 := uvx --quiet --directory server --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

# A CI runner brings several versions of Node: take the one in .nvmrc. Elsewhere, the one in PATH.
NODE_BIN := $(lastword $(sort $(wildcard $(RUNNER_TOOL_CACHE)/node/$(shell cat .nvmrc).*/x64/bin)))
ifneq ($(NODE_BIN),)
export PATH := $(NODE_BIN):$(PATH)
endif

.PHONY: serve run build lint format test-unit test-integration image clean

node_modules: package.json package-lock.json .nvmrc
	@node --version | grep -q "^v$$(cat .nvmrc)\." || { echo "This needs Node $$(cat .nvmrc), found $$(node --version)"; exit 1; }
	npm ci --no-fund --no-audit
	@touch $@

serve: build
	@echo "http://localhost:$${PORTAL_PORT:-8100} (Ctrl-C stops it)"
	$(UV) portal-server

run: node_modules
	npm run dev

build: node_modules
	npm run build

lint: node_modules
	npm run lint
	$(UV) ruff check src tests integration
	$(UV) ruff format --check src tests integration
	$(UV) mypy src
	$(FLAKE8) src tests integration

format: node_modules
	npm run format
	$(UV) ruff check --fix src tests integration
	$(UV) ruff format src tests integration

test-unit: node_modules
	npm test
	$(UV) pytest -q -p no:cacheprovider

test-integration: build  ## the files of this repository, then each connection against its real tool (Docker)
	uv sync --quiet --directory server
	integration/run.sh
	$(UV) pytest -q -p no:cacheprovider integration
	integration/keycloak.sh  # last: its cluster needs the memory of the containers above

image:
	@echo "nothing to do: the portal is not deployed yet"

clean:
	rm -rf node_modules dist server/.venv server/.mypy_cache server/.ruff_cache
