# AGENTS.md — e2e/cdc/

For AI coding agents. Human docs, with what is checked and why: [README.md](README.md). The batch test:
[../AGENTS.md](../AGENTS.md).

## Layout

```
e2e/cdc/
├── Makefile                      # contract targets; test-integration = tools and deps of k8s/, then the script
├── scripts/kind-cdc-e2e.sh       # cluster, sources, CDC, the check, diagnostics; uses ../scripts/kind-lib.sh
├── scripts/install-cdc.sh        # kafka and cdc-applier on a cluster that exists; also for the quickstart
├── scripts/install-observability.sh  # Prometheus and Grafana on a cluster with CDC; waits for their data
├── src/cdc_e2e/
│   ├── tables.py                 # captured tables, from the ConfigMap cdc-applier-jobs
│   ├── sources.py                # PostgreSQL and MySQL behind one interface
│   ├── silver.py                 # reads the Delta tables
│   ├── comparison.py             # source rows and silver rows -> what differs
│   ├── changes.py                # the statements that change the sources
│   ├── scenario.py               # snapshot, heartbeat, changes, reload
│   ├── follow.py                 # cdc-follow: wait until one change is in silver, and say how long it took
│   └── cli.py                    # cdc-e2e <ConfigMap file>
└── tests/unit/                   # the comparison and the scenario on fakes; that they match the charts
```

## Commands

```bash
make -C e2e/cdc lint              # ruff, flake8, mypy, shellcheck
make -C e2e/cdc test-unit         # no cluster
make -C e2e/cdc test-integration  # kind; not possible in the sandbox (no kind, no quay.io)
```

The check itself needs no cluster: `cdc-e2e` works against any databases, Kafka Connect and applier that use the
charts' connector configuration and job files. That is how to develop it in the sandbox.

## Invariants — do not break

1. The charts run with `values-local.yaml` as it is. Do not relax a security default here.
2. The comparison looks at every key and every value. Do not replace it with a row count.
3. A statement that changes no row fails the test, and a reload of a table that was not stale fails it too.
4. Every captured table has an insert, an update and a delete in `changes.py` (a unit test checks it).
5. Passwords are read from the cluster's Secrets, never written in the script.
6. `install-cdc.sh` stays usable on its own: it creates no cluster and no source database.
   [e2e/observability](../observability/AGENTS.md) uses it too.

## How to

- **A table is added to the connectors and the applier's jobs**: a unit test fails until `changes.py` has its three
  operations. Nothing else names the tables.
- **Strimzi, Kafka or Debezium gets a new version**: change the chart and `cdc/infra/connect/Dockerfile` together;
  a unit test compares them.
- **A type is stored differently in silver**: `comparable()` in `comparison.py` is the only place that knows types.

## Decisions and gotchas

- A component of its own: batch and CDC share the charts but no image and no failure cause.
- The Connect image is built here with `make -C cdc image-strimzi`, the recipe of the published image, not by Strimzi in the
  cluster: that would need a registry and download the plugins in a place that no cache reaches.
- The reload drops a table from the publication for a moment. PostgreSQL decides per transaction what it sends,
  so the change of `sales.payments` that follows tells when CDC is past the missed one.
- The test changes the databases as `oltp`, which owns the tables and the publication.
- `cli.run()` ends with `os._exit`: a program that used `deltalake` was seen hanging at interpreter shutdown.
- The steps of the demo that need CDC run here, not in a third cluster job: this cluster has CDC already.
- `cdc-follow` measures from the commit in the database (`_cdc_source_ts`) to the write in silver
  (`_silver_processed_at`), so its own polling does not count.
- `tables.py` reads the left-out columns from `cdc/connectors/instances`. The comparison fails when one arrives, and when a name
  is not a column of the source: Debezium says nothing about such a mistake.
- MySQL does not log cascaded deletes, so `changes.py` deletes shipment events before their shipment.
