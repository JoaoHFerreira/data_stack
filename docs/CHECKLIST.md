# Build checklist

Tasks run **one at a time**, in this order. Each task ends with its component's
`AGENTS.md` written and this file updated.

Legend: ✅ done · 🟡 in progress (partial) · ⬜ not started

| # | Component | Folder | Status | What exists | What is missing |
|---|-----------|--------|--------|-------------|-----------------|
| 0 | Airflow DAG factory | `airflow/` | ✅ | single DAG file, YAML domains, operator factory, 51 tests, Makefile, README, AGENTS.md | example pipelines using the processors (task 11) |
| 1 | OLTP simulator | `oltp_simulator/` | 🟡 | schema (PG + MySQL), generators, seed | workload simulator, CLI, compose, Dockerfile, tests, Makefile, AGENTS.md |
| 2 | Bronze DuckDB | `processors/duckdb/bronze/` | ✅ | full spec; 154 unit + 26 integration tests pass; lint (ruff, mypy) clean; image builds (725 MB), e2e run OK; Makefile, README, AGENTS.md | review: image size |
| 3 | Bronze Spark | `processors/spark/bronze/` | 🟡 | package (dialects, JDBC, reader, writer, storage) | Dockerfile, tests, Makefile, README, AGENTS.md |
| 4 | Bronze Rust | `processors/rust/bronze/` | 🟡 | crate modules (sources, writer, storage) | pipeline/CLI wiring, Dockerfile, tests, Makefile, README, AGENTS.md |
| 5 | Silver (spec + DuckDB) | `processors/SILVER_JOB_SPEC.md`, `processors/duckdb/silver/` | 🟡 | spec, plan/SQL generation | pipeline wiring, CLI, Dockerfile, tests, Makefile, docs |
| 6 | Silver Spark | `processors/spark/silver/` | ⬜ | | everything |
| 7 | Silver Rust | `processors/rust/silver/` | ⬜ | | everything |
| 8 | Silver conformance | `processors/silver_conformance/` | ⬜ | | fixtures, expected outputs, cross-engine runner |
| 9 | CDC (Debezium + applier) | `cdc/` | 🟡 | Connect image, connector templates, cdcctl, event parsing | applier merge into Delta, compose, e2e tests, Makefile, docs |
| 10 | Kubernetes charts | `k8s/` | 🟡 | RUNTIME_CONTRACT.md, common library chart, tool scripts | all component charts, helm-unittest, kubeconform, Makefile, docs |
| 11 | Terraform | `terraform/` | 🟡 | lake, irsa_role, iam_workloads modules with tests | network, eks, registry, databases, kafka, platform, github_oidc, envs, docs |
| 12 | CI/CD | `.github/`, `ci/` | 🟡 | ci/ scripts, components.toml, test services | workflows, composite actions, dependabot, docs |
| 13 | Integration | root, `airflow/dags/domains/` | ⬜ | | root README/AGENTS.md/Makefile, example pipelines |
| 14 | Review + fixes | all | ⬜ | | code review, per-component gaps list, fixes, final test run, tree |

## Log

- 2026-12-20: task 2 (DuckDB bronze) finished by the main session while task 1 runs: Dockerfile (uv via PyPI, extensions baked, proxy CA as build secret), Makefile, README, AGENTS.md.
- 2026-12-20: switched from 9 parallel agents (stopped twice by usage limits) to one task at a time.
