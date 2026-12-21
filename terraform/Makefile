# terraform/ — targets of docs/component-contract.md. CI: make -C terraform <target>.
#
# Tools come from PATH, or from TOOLS_DIR (make tools). Offline sandboxes only:
#   scripts/mirror-providers.sh <dir> && export TF_CLI_CONFIG_FILE=<dir>/terraformrc

TOOLS_DIR ?= $(CURDIR)/.bin
export PATH := $(TOOLS_DIR)/bin:$(PATH)
export TFLINT_PLUGIN_DIR ?= $(TOOLS_DIR)/tflint-plugins
export CHECKPOINT_DISABLE := 1
export TF_IN_AUTOMATION := 1

MODULES := $(sort $(dir $(wildcard modules/*/main.tf)))
ENVS    := $(sort $(dir $(wildcard envs/*/main.tf)))
ROOTS   := $(MODULES) $(ENVS)
TF      := terraform
INIT    := $(TF) init -backend=false -input=false -lockfile=readonly

.PHONY: help tools lock fmt docs docs-check lint fmt-check validate tflint scan test-unit test-integration image clean

help:
	@echo "targets: lint test-unit test-integration image clean | tools lock fmt"

tools: ## pinned terraform, tflint (+aws ruleset), trivy, kind into $(TOOLS_DIR)
	TOOLS_DIR=$(TOOLS_DIR) scripts/install-tools.sh

lock: ## regenerate every lock file (linux_amd64, linux_arm64, darwin_arm64); FS_MIRROR=<dir> offline
	scripts/lock-providers.sh $(if $(FS_MIRROR),--fs-mirror $(FS_MIRROR))

fmt:
	$(TF) fmt -recursive

lint: fmt-check docs-check validate tflint scan

docs: ## regenerate the Inputs/Outputs tables of modules/*/README.md
	python3 scripts/gen-docs.py

docs-check:
	python3 scripts/gen-docs.py --check

fmt-check:
	$(TF) fmt -check -recursive -diff

validate:
	@set -e; for d in $(ROOTS); do \
	  (cd $$d && $(INIT) >/dev/null && $(TF) validate -no-color >/dev/null) \
	    && echo "valid   $$d" || { echo "INVALID $$d"; cd $$d && $(TF) validate -no-color; exit 1; }; \
	done
	@diff -r -x .terraform -x terraform.tfvars -x backend.hcl.example -x '*.tfstate*' envs/aws-dev envs/aws-prod \
	  && echo "aws-dev and aws-prod share the same code (only tfvars and backend differ)"

tflint:
	@set -e; for d in $(ROOTS); do tflint --chdir=$$d --config=$(CURDIR)/.tflint.hcl --format=compact; done; echo "tflint clean"

scan:
	trivy config --skip-version-check --skip-check-update --quiet --exit-code 1 \
	  --severity HIGH,CRITICAL --skip-dirs '**/.terraform' .

test-unit: ## terraform test with mock providers: no credentials, no network, no Docker
	@set -e; for d in $(ROOTS); do \
	  (cd $$d && $(INIT) >/dev/null && $(TF) test -no-color > .terraform/test.log 2>&1) \
	    && echo "pass  $$d  $$(tail -1 $$d/.terraform/test.log)" \
	    || { echo "FAIL  $$d"; cat $$d/.terraform/test.log; exit 1; }; \
	done

# Real apply of envs/local (kind + pipeline-runtime + MinIO + OLTP sources), then destroy.
# Needs Docker and ~4 GB free RAM. KEEP=1 keeps the cluster.
# Seed and workload are off, as in the k8s smoke test: they need oltp-simulator:dev inside the
# cluster, which this apply creates. The databases, their users and CDC settings are installed.
LOCAL_VARS ?= -var 'release_overrides={oltp={seed={enabled=false},workload={enabled=false}}}'
test-integration:
	$(MAKE) -C ../k8s deps
	cd envs/local && $(TF) init -input=false >/dev/null && \
	$(TF) apply -auto-approve -input=false $(LOCAL_VARS) && $(TF) output && \
	{ [ -n "$(KEEP)" ] || $(TF) destroy -auto-approve -input=false $(LOCAL_VARS); }

image:
	@echo "nothing to do"

clean:
	find . -name .terraform -type d -prune -exec rm -r {} +
	rm -f envs/local/terraform.tfstate envs/local/terraform.tfstate.backup
