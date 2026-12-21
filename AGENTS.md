# AGENTS.md — repository root

Rules for AI coding agents working anywhere in this repository. Every component has its
own `AGENTS.md` with exact commands, invariants and gotchas: **read it before editing that
component** (map in [README.md](README.md#documentation)). This file only holds what
applies everywhere.

## Before you start

1. New to the repository: read [docs/architecture.md](docs/architecture.md) (flow, decisions,
   what does not exist yet, glossary). Then the open points in
   [docs/CHECKLIST.md](docs/CHECKLIST.md#open-points): pick or confirm your task there.
   [docs/ROADMAP.md](docs/ROADMAP.md) lists future topics: do not start a chapter before the
   owner has discussed it.
2. Read [docs/component-contract.md](docs/component-contract.md) and, for anything that runs
   in Kubernetes or is named in a pipeline, [k8s/RUNTIME_CONTRACT.md](k8s/RUNTIME_CONTRACT.md).
3. Read the component's `README.md` and `AGENTS.md`, and the spec it implements
   (`processors/BRONZE_JOB_SPEC.md`, `processors/SILVER_JOB_SPEC.md`, `cdc/CDC_SPEC.md`).
4. Check `git status`: another agent may be working in a folder at the same time. Do not
   touch folders that belong to another task in progress.

## Rules

- **Component contract.** Every component folder has a `Makefile` with `lint`,
  `test-unit`, `test-integration`, `image`, `clean` (targets that do not apply print
  `nothing to do`). `test-unit` needs nothing external. CI only ever calls
  `make -C <path> <target>`; a new component is registered in
  [ci/components.toml](ci/components.toml) (`make -C ci test-unit` checks it).
- **Specs are contracts.** A job spec change updates the spec and every engine that
  implements it in the same change; engines never add keys outside `engine_options`.
- **Runtime names are contracts.** Namespaces, service accounts, `lake-config`, `db-*`
  ConfigMaps/Secrets, image names: change them only together with the charts, Terraform
  and pipelines (see RUNTIME_CONTRACT.md).
- **Airflow only orchestrates.** Pipelines are YAML in `airflow/dags/domains/<domain>/`;
  compute is an image started by `kubernetes_pod`. No new `.py` DAG files.
- **No secrets.** Never commit passwords, keys, tokens, kubeconfigs or `.env` files. Jobs
  name env vars (`password_env`), pipelines reference Kubernetes Secrets, the cloud uses
  IRSA/OIDC. Development passwords (`test`/`test`) only in test and local values.
- **At most two tasks at a time** across the whole repository (one per agent, two agents).
- **Finishing a task** means, in the same change:
  1. `make -C <component> lint test-unit` (and `test-integration` when the services are
     available: `scripts/dev-services.sh up`) pass, and you report the numbers;
  2. the task's row in docs/CHECKLIST.md is updated (open point, component status, limits);
     its build history is a record and is not extended;
  3. the component's `AGENTS.md` (and README.md if behaviour changed) is updated.
- **Docs describe what exists.** Mark what is not built as such. Do not write numbers that go
  stale (test counts, dates of runs) or notes about one session. A label with parentheses in a
  Mermaid flowchart needs quotes and `<name>` must be `&lt;name&gt;`; sequence text cannot
  contain `;` or `<name>`. Run `make check-docs`, and look at a changed diagram on GitHub.
- **"The sandbox"** in component docs means a cloud development environment with a restricted
  network (some registries blocked, a TLS-intercepting proxy). Elsewhere, ignore those notes.
- **Checkpoints.** Long work is snapshotted with `scripts/checkpoint.sh save "<message>"`
  (also `make checkpoint`); `scripts/checkpoint.sh loop` saves every 10 min. Restore with
  `scripts/checkpoint.sh list` / `restore <ref>`. Checkpoints never touch the branch.
- **Commits.** Do not commit or push unless the user asks; never rewrite shared history.
- **Generated and heavy files** (`.venv*`, `target/`, `data/`, images, caches) are never
  committed; see `.gitignore`.

## Pull requests

Every change reaches `main` through a pull request, also when an agent writes it.

1. **One open point per PR**, on its own branch from an up-to-date `main`. Unrelated fixes
   get their own PR.
2. **The description always has What, Why and Reference docs**, in that order, from
   [.github/pull_request_template.md](.github/pull_request_template.md):
   - *What*: the change and the components it touches.
   - *Why*: the problem or decision behind it, and the alternatives rejected.
   - *Reference docs*: links to the repository docs it changes or relies on (AGENTS.md,
     specs, contracts, the CHECKLIST row) and to external docs. "None" needs a reason.
3. **Persist the change in AGENTS.md, in the same PR.** The AGENTS.md of each touched
   component records new behaviour, decisions, commands and gotchas; this file records what
   applies everywhere. A PR whose knowledge exists only in its description is not finished.
4. **Report checks honestly**: commands and numbers, and what was not run and why. Never
   skip or disable a test to get green.
5. Merging is the owner's decision; agents open PRs and do not merge them unless asked.

## Commands

```bash
scripts/dev-services.sh up                      # PostgreSQL, MySQL, Docker for integration tests
make components                                 # registry: name -> folder
make lint test-unit                             # every component (KEEP_GOING=0 to stop early)
make test-unit COMPONENTS="airflow cdc"         # some components, by name or folder
make -C <component> test-integration            # one component
make check-docs                                 # links, commands and diagrams in the docs
make root-test                                  # the root Kaggle CLI tests (tests/, dummy credentials)
pre-commit install                              # optional hooks (.pre-commit-config.yaml)
```

Airflow DAG tests against the real runtime need its venv: `make -C airflow airflow-venv`
(or `AIRFLOW_VENV=<path>`).

## Where things are

| You change | Also check |
|-----------|-----------|
| a processor | its spec, the other engines of that layer, `processors/silver_conformance/` (silver), the image name in RUNTIME_CONTRACT.md |
| `cdc/` | `k8s/charts/kafka`, `k8s/charts/cdc-applier`, `airflow/dags/domains/commerce/cdc_*.yaml` |
| a pipeline YAML | `tests/dag_factory/` (`make -C airflow test-unit test-integration`) |
| a chart | `k8s/RUNTIME_CONTRACT.md`, `terraform/modules/platform`, helm-unittest in the chart |
| Terraform | `make -C terraform lint test-unit`, the charts' values-aws.yaml |
| CI | `ci/components.toml`, `make -C ci lint test-unit` |
