# Root Makefile: runs a contract target (docs/component-contract.md) in every component.
#
#   make lint                          # every enabled component of ci/components.toml
#   make test-unit COMPONENTS="airflow cdc"   # only these (registry names or folders)
#   make image IMAGE_TAG=1.0.0         # variables are passed through to each component
#   make components                    # list name -> folder
#
# The component list comes from ci/components.toml (the CI registry), so the root never
# drifts from what CI builds. A failing component does not stop the others; the summary
# lists the failures and the exit code is non-zero (KEEP_GOING=0 stops at the first one).
SHELL      := bash
PYTHON     ?= python3
KEEP_GOING ?= 1

# "name=path" of the enabled components, in registry order (ci/scripts/resolve_components.py
# reads ci/components.toml through registry.py: the same loader and rules as CI).
REGISTRY := $(shell $(PYTHON) ci/scripts/resolve_components.py --registry)
ALL_NAMES := $(foreach pair,$(REGISTRY),$(firstword $(subst =, ,$(pair))))
# COMPONENTS: registry names (cdc, duckdb-bronze) or folders (processors/duckdb/bronze).
COMPONENTS ?= $(ALL_NAMES)
path_of = $(or $(lastword $(subst =, ,$(filter $(1)=%,$(REGISTRY)))),$(1))
DIRS := $(foreach c,$(COMPONENTS),$(call path_of,$(c)))

TARGETS := lint test-unit test-integration image clean

# The steps of the demo (docs/demo.md), each a command of e2e/demo/demo.sh.
DEMO_STEPS := demo-source demo-run demo-gold demo-break-row demo-quarantine demo-quality demo-change-order demo-ui

.PHONY: $(TARGETS) check-docs components help dev-services checkpoint demo demo-full demo-down check-components $(DEMO_STEPS)


# A name that is not a component (or an empty list) stops the target before anything runs.
check-components:
	@$(PYTHON) ci/scripts/resolve_components.py $(COMPONENTS) >/dev/null

$(TARGETS): check-components
	@failed=(); for dir in $(DIRS); do \
	  if [ ! -f "$$dir/Makefile" ]; then echo "== $$dir: no Makefile, skipped"; continue; fi; \
	  echo "== make -C $$dir $@"; \
	  if ! $(MAKE) --no-print-directory -C "$$dir" $@; then \
	    failed+=("$$dir"); [ "$(KEEP_GOING)" = 1 ] || break; \
	  fi; \
	done; \
	if [ $${#failed[@]} -gt 0 ]; then echo "== $@ FAILED in: $${failed[*]}"; exit 1; fi; \
	echo "== $@ ok: $(DIRS)"

components:  ## list the registered components (name -> folder)
	@for pair in $(REGISTRY); do echo "$${pair/=/ -> }"; done

check-docs:  ## links, anchors, make commands and diagrams in every Markdown file
	$(PYTHON) ci/scripts/check_docs.py

dev-services:  ## start PostgreSQL, MySQL and Docker for integration tests
	scripts/dev-services.sh up

demo:  ## the platform on kind, to show it: databases, Airflow, the pipeline up to gold (docs/demo.md)
	@e2e/demo/demo.sh start

demo-full:  ## the same with CDC and the Grafana dashboards; needs more memory
	@e2e/demo/demo.sh start full

$(DEMO_STEPS):
	@e2e/demo/demo.sh $(@:demo-%=%)

demo-down:  ## remove the demo
	@e2e/demo/demo.sh down

checkpoint:  ## snapshot the working tree into refs/checkpoints/*
	scripts/checkpoint.sh save

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/'
	@echo "$(DEMO_STEPS): the steps to show, one by one"
	@echo "lint test-unit test-integration image clean: run in COMPONENTS (default: all of ci/components.toml)"
