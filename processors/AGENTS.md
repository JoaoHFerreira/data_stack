# AGENTS.md: processors/

Instructions for AI coding agents. Human docs: [README.md](README.md). This page holds what the
processors share; read the `AGENTS.md` of the engine you edit too.

## Commands

```bash
make lint test-unit COMPONENTS="duckdb-bronze duckdb-silver"    # likewise spark-*, rust-*
make test-unit COMPONENTS=silver-conformance                    # the comparator, no engine
make -C processors/silver_conformance test-integration          # silver engines against golden files
make -C processors/duckdb/gold lint test-unit test-integration  # gold
```

Spark needs a JRE for integration tests and Rust compiles for a while; keep virtual environments
and Cargo targets outside the repository (`UV_PROJECT_ENVIRONMENT`, `CARGO_TARGET_DIR`).

## Invariants

1. The spec is the contract: [BRONZE_JOB_SPEC.md](BRONZE_JOB_SPEC.md),
   [SILVER_JOB_SPEC.md](SILVER_JOB_SPEC.md). Change the spec first, then all three engines of
   that layer in the same change. Gold ([GOLD_JOB_SPEC.md](GOLD_JOB_SPEC.md)) has one engine, on
   purpose; its rules mean the same as in silver.
2. Same CLI, exit codes and last-line JSON result on every engine; pipelines depend on them.
3. An engine adds tuning only under its own `engine_options` entry. Other unknown keys are an
   error.
4. Credentials never go in a job file.
5. Gold follows [docs/business-rules.md](../docs/business-rules.md); a rule there changes only with the
   owner.
6. Image names are `<engine>-<layer>` and are part of
   [RUNTIME_CONTRACT.md](../k8s/RUNTIME_CONTRACT.md).

## Gotchas

- A silver engine that disagrees with a golden file is wrong until proven otherwise: see
  [silver_conformance/AGENTS.md](silver_conformance/AGENTS.md). Check that the suite reports
  `passed`; a missing engine is only `skipped`.
- Bronze has no cross-engine suite. After a bronze change, compare the engines' tests yourself.

## Also check

[ci/components.toml](../ci/components.toml) (specs trigger the engines), the pipelines in
[airflow/dags/domains](../airflow/dags/domains) and [docs/code-style.md](../docs/code-style.md).
