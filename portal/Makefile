# portal — targets from docs/component-contract.md (CI calls `make -C portal <target>`).
#
#   make run        the portal on http://localhost:5173, reloads while you edit
#   make build      one file, dist/index.html: open it in a browser, no server needed
#   make lint       biome (format and rules) + TypeScript
#   make test-unit  the logic, and a person who clicks through each flow (no browser, no network)
#   make format     repair what biome can repair

# A CI runner brings several versions of Node: take the one in .nvmrc. Elsewhere, the one in PATH.
NODE_BIN := $(lastword $(sort $(wildcard $(RUNNER_TOOL_CACHE)/node/$(shell cat .nvmrc).*/x64/bin)))
ifneq ($(NODE_BIN),)
export PATH := $(NODE_BIN):$(PATH)
endif

.PHONY: run build lint format test-unit test-integration image clean

node_modules: package.json package-lock.json .nvmrc
	@node --version | grep -q "^v$$(cat .nvmrc)\." || { echo "This needs Node $$(cat .nvmrc), found $$(node --version)"; exit 1; }
	npm ci --no-fund --no-audit
	@touch $@

run: node_modules
	npm run dev

build: node_modules
	npm run build

lint: node_modules
	npm run lint

format: node_modules
	npm run format

test-unit: node_modules
	npm test

test-integration: build  ## nothing to integrate with yet: proves that the page can be built

image:
	@echo "nothing to do: the portal is not deployed yet"

clean:
	rm -rf node_modules dist
