# k8s/: Helm charts of the data stack. Targets per docs/component-contract.md.
#   make tools            pinned helm, helm-unittest, kubeconform, promtool, kind, kubectl -> .bin/
#   make deps             chart dependencies (library chart, Airflow, Strimzi, Prometheus; scripts/deps.lock)
#   make lint             helm lint --strict + kubeconform -strict, every chart x values file
#   make test-unit        helm-unittest suites and the alert rules with promtool (no cluster)
#   make test-queries     the exporter's query on waiting pipelines, on the database of a real Airflow (Docker)
#   make test-integration test-queries, then the kind smoke test (Docker, ~3 GB RAM)
#   make template CHART=kafka VALUES=local   render one chart
SHELL := /bin/bash
BIN := $(CURDIR)/.bin
export PATH := $(BIN):$(PATH)
export HELM_PLUGINS := $(BIN)/helm-plugins
CHARTS := pipeline-runtime minio oltp-simulator kafka cdc-applier airflow trino metabase processor-job observability
CHART ?= pipeline-runtime
VALUES ?= local

.PHONY: all tools deps lint test-unit test-queries test-integration template sync-connectors image clean

all: lint test-unit

tools:
	@scripts/install-tools.sh

$(BIN)/helm $(BIN)/kubeconform $(BIN)/promtool:
	@scripts/install-tools.sh helm helm-unittest kubeconform promtool

deps: $(BIN)/helm
	@scripts/deps.sh

lint: $(BIN)/helm $(BIN)/kubeconform deps
	@scripts/lint.sh

test-unit: $(BIN)/helm $(BIN)/promtool deps
	@test -d $(HELM_PLUGINS)/helm-unittest || scripts/install-tools.sh helm-unittest
	@set -e; for c in $(CHARTS); do helm unittest --strict charts/$$c; done
	@scripts/test-alerts.sh

test-queries:
	@scripts/test-queries.sh

test-integration: test-queries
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
