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

# "name path" pairs of the enabled components, in registry order (tomllib: Python >= 3.11).
REGISTRY := $(shell $(PYTHON) -c 'import tomllib; d = tomllib.load(open("ci/components.toml", "rb")); print(" ".join(n + "=" + c["path"] for n, c in d["components"].items() if c.get("enabled", True)))')
ALL_NAMES := $(foreach pair,$(REGISTRY),$(firstword $(subst =, ,$(pair))))
# COMPONENTS: registry names (cdc, duckdb-bronze) or folders (processors/duckdb/bronze).
COMPONENTS ?= $(ALL_NAMES)
path_of = $(or $(lastword $(subst =, ,$(filter $(1)=%,$(REGISTRY)))),$(1))
DIRS := $(foreach c,$(COMPONENTS),$(call path_of,$(c)))

TARGETS := lint test-unit test-integration image clean

.PHONY: $(TARGETS) check-docs components help root-test lint-root dev-services checkpoint

FLAKE8   := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8
ROOT_SRC := main.py src tests --exclude tests/dag_factory

lint: lint-root

$(TARGETS):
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

root-test:  ## tests of the root Python project (Kaggle CLI in src/, tests/)
	uv run pytest tests --ignore=tests/dag_factory

lint-root:  ## ruff + flake8 (docs/code-style.md) on the Kaggle CLI; tests/dag_factory is airflow's
	uv run --quiet --with ruff ruff check $(ROOT_SRC)
	uv run --quiet --with ruff ruff format --check $(ROOT_SRC)
	$(FLAKE8) $(ROOT_SRC)

check-docs:  ## links, anchors, make commands and diagrams in every Markdown file
	$(PYTHON) ci/scripts/check_docs.py

dev-services:  ## start PostgreSQL, MySQL and Docker for integration tests
	scripts/dev-services.sh up

checkpoint:  ## snapshot the working tree into refs/checkpoints/*
	scripts/checkpoint.sh save

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/'
	@echo "lint test-unit test-integration image clean: run in COMPONENTS (default: all of ci/components.toml)"
