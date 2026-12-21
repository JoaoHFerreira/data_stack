# k8s/: Helm charts of the data stack. Targets per docs/component-contract.md.
#   make tools            pinned helm, helm-unittest, kubeconform, kind, kubectl -> .bin/
#   make deps             chart dependencies (library chart, Airflow 1.22.0, Strimzi 1.4.0)
#   make lint             helm lint --strict + kubeconform -strict, every chart x values file
#   make test-unit        helm-unittest suites (no cluster)
#   make test-integration kind smoke test (Docker, ~3 GB RAM)
#   make template CHART=kafka VALUES=local   render one chart
SHELL := /bin/bash
BIN := $(CURDIR)/.bin
export PATH := $(BIN):$(PATH)
export HELM_PLUGINS := $(BIN)/helm-plugins
CHARTS := pipeline-runtime minio oltp-simulator kafka cdc-applier airflow metabase processor-job
CHART ?= pipeline-runtime
VALUES ?= local

.PHONY: all tools deps lint test-unit test-integration template sync-connectors image clean

all: lint test-unit

tools:
	@scripts/install-tools.sh

$(BIN)/helm $(BIN)/kubeconform:
	@scripts/install-tools.sh helm helm-unittest kubeconform

deps: $(BIN)/helm
	@scripts/deps.sh

lint: $(BIN)/helm $(BIN)/kubeconform deps
	@scripts/lint.sh

test-unit: $(BIN)/helm deps
	@test -d $(HELM_PLUGINS)/helm-unittest || scripts/install-tools.sh helm-unittest
	@set -e; for c in $(CHARTS); do helm unittest --strict charts/$$c; done

test-integration:
	@scripts/install-tools.sh
	@$(MAKE) --no-print-directory deps
	@scripts/kind-smoke.sh

template: $(BIN)/helm deps
	@helm template $(CHART) charts/$(CHART) -f charts/$(CHART)/values-$(VALUES).yaml \
	  --namespace $$(awk '/data-stack.io\/namespace:/ {print $$2}' charts/$(CHART)/Chart.yaml)

sync-connectors:
	@scripts/sync-connectors.sh

image:
	@echo "nothing to do: k8s/ builds no image"

clean:
	rm -rf .out .cache charts/*/charts
