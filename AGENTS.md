# AGENTS.md — repository root

Rules for AI coding agents working anywhere in this repository. Every component has its
own `AGENTS.md` with exact commands, invariants and gotchas: **read it before editing that
component** (map in [README.md](README.md#documentation)). This file only holds what
applies everywhere. Every document, by question: [docs/README.md](docs/README.md).

## Before you start

1. New to the repository: read [docs/architecture.md](docs/architecture.md) (flow, decisions,
   what does not exist yet, glossary). Then the open points in
   [docs/CHECKLIST.md](docs/CHECKLIST.md#open-points): pick or confirm your task there.
   [docs/GAPS.md](docs/GAPS.md) has the evidence and proposed fix of the open points; a fix removes
   its section there.
   [docs/ROADMAP.md](docs/ROADMAP.md) lists future topics: do not start a chapter before the
   owner has discussed it, or the [delegate](.claude/agents/owner-delegate.md) has chosen a part of it.
2. Read [docs/component-contract.md](docs/component-contract.md) and, for anything that runs
   in Kubernetes or is named in a pipeline, [k8s/RUNTIME_CONTRACT.md](k8s/RUNTIME_CONTRACT.md).
3. Read the component's `README.md` and `AGENTS.md`, and the spec it implements
   (`processors/BRONZE_JOB_SPEC.md`, `processors/SILVER_JOB_SPEC.md`, `processors/GOLD_JOB_SPEC.md`, `cdc/CDC_SPEC.md`).
4. Check `git status` and the open pull requests: another agent may be working in a folder at
   the same time. Do not touch folders that belong to another task in progress.
5. The owner answers a question, such as "question 1: yes"? Its row says what it starts. Move the answer to the
   [decisions](docs/CHECKLIST.md#decisions), remove the row, and do that work.
6. Check the [open questions](docs/QUESTIONS.md) and the [decisions](docs/CHECKLIST.md#decisions)
   before asking a question or proposing something. A new question for the owner goes into the first.

Claude Code users: `/gap-analysis` ([skill](.claude/skills/gap-analysis/SKILL.md)) finds and ranks
what is missing, with a model tier for each gap, and can run gaps in parallel when the owner asks.

## Rules

- **Component contract.** Every component folder has a `Makefile` with `lint`,
  `test-unit`, `test-integration`, `image`, `clean` (targets that do not apply print
  `nothing to do`). `test-unit` needs nothing external. CI only ever calls
  `make -C <path> <target>`; a new component is registered in
  [ci/components.toml](ci/components.toml) (`make -C ci test-unit` checks it).
- **Specs are contracts.** A job spec change updates the spec and every engine that
  implements it in the same change; engines never add keys outside `engine_options`.
- **Business rules are the owner's.** A gold table or a dashboard follows
  [docs/business-rules.md](docs/business-rules.md); changing a rule there needs the owner.
- **Runtime names are contracts.** Namespaces, service accounts, `lake-config`, `db-*`
  ConfigMaps/Secrets, image names: change them only together with the charts, Terraform
  and pipelines (see RUNTIME_CONTRACT.md).
- **Airflow only orchestrates.** Pipelines are YAML in `airflow/dags/domains/<domain>/`;
  compute is an image started by `kubernetes_pod`. No new `.py` DAG files.
- **No secrets.** Never commit passwords, keys, tokens, kubeconfigs or `.env` files. Jobs
  name env vars (`password_env`), pipelines reference Kubernetes Secrets, the cloud uses
  IRSA/OIDC. Development passwords (`test`/`test`) only in test and local values.
- **At most two tasks at a time** across the whole repository (one per agent, two agents), unless the owner names a
  higher number in the same conversation.
- **Finishing a task** means, in the same change:
  1. `make -C <component> lint test-unit` (and `test-integration` when the services are
     available: `scripts/dev-services.sh up`) pass, and you report the numbers;
  2. the task's row in docs/CHECKLIST.md is updated (open point, component status, limits);
  3. the component's `AGENTS.md` (and README.md if behaviour changed) is updated.
- **The delegate decides, the owner looks once a week.** Where a document here says that something needs the owner or waits for the owner,
  ask the agent [owner-delegate](.claude/agents/owner-delegate.md) first. Its page says what it may decide and what stays with the owner. Give it the
  question and where the evidence is, not the answer that you want. What it decides is written into
  [Decisions](docs/CHECKLIST.md#decisions), in the pull request that carries it out. It never decides about its own page.
- **Finish one, start the next.** When a task is finished, ask the delegate for the next one. Start nothing that it did not choose, unless the owner
  asks for it. What the owner says goes before what the delegate decided.
- **Docs describe what exists.** Mark what is not built as such. Do not write numbers that go
  stale (test counts, dates of runs) or notes about one session. A label with parentheses in a
  Mermaid flowchart needs quotes and `<name>` must be `&lt;name&gt;`; sequence text cannot
  contain `;` or `<name>`. Run `make check-docs`, and look at a changed diagram on GitHub.
- **"The sandbox"** in component docs means a cloud development environment with a restricted
  network (some registries blocked, a TLS-intercepting proxy). Elsewhere, ignore those notes.
- **Checkpoints.** Long work is snapshotted with `scripts/checkpoint.sh save "<message>"`
  (also `make checkpoint`); `scripts/checkpoint.sh loop` saves every 10 min. Restore with
  `scripts/checkpoint.sh list` / `restore <ref>`. Checkpoints never touch the branch. They are
  local refs: on a cloud machine they disappear with it, so also push a branch.
- **Commits.** Commit and push for a task that the owner asked for or the delegate chose, on its own branch, and for nothing else; never rewrite
  shared history.
- **Generated and heavy files** (`.venv*`, `target/`, `data/`, images, caches) are never
  committed; see `.gitignore`.
- **License.** [Apache 2.0](LICENSE): a package file that names a license says `Apache-2.0`. Do not copy code from elsewhere
  into this repository without checking its license.

## Starting in a cloud session

A cloud session gets a new machine with a clean clone. Nothing outside Git survives from the
session before: no databases, virtual environments, images, caches or checkpoints.

1. `scripts/dev-services.sh setup` (as root, about a minute): installs PostgreSQL and MySQL with
   the settings the tests need, and starts them and Docker. Later, `up` and `status`.
2. Lint and unit tests: `make lint test-unit COMPONENTS=<name>`. They fetch what they need, with two exceptions, each
   once per machine: `terraform` stops without `make -C terraform tools` and its providers (the table below), and
   `airflow` **skips** the tests that build the DAGs without `make -C airflow airflow-venv`. Integration tests need
   step 1.
3. Before you stop, leave the state in Git: push the branch, record decisions in
   [docs/CHECKLIST.md](docs/CHECKLIST.md#decisions) and questions in [docs/QUESTIONS.md](docs/QUESTIONS.md). What exists only
   in the chat is lost.

Known limits of this kind of machine, and what to do:

| Limit | What to do |
|-------|-----------|
| kind does not start (`kubeadm wait-control-plane` times out) | render and lint locally; `k8s`, `e2e`, `e2e-cdc`, `e2e-observability` and `terraform` integration tests run in the pull request's CI |
| HTTPS goes through a TLS-inspecting proxy | image builds: `DOCKER_BUILD_ARGS="--network host --build-arg HTTPS_PROXY=$HTTPS_PROXY --secret id=ca,src=<CA file>"`; Spark images also take `BUILD_CA=<CA file>`, the simulator's secret is `extra_ca` |
| registry.terraform.io is blocked | `terraform/scripts/mirror-providers.sh <dir>`, then `export TF_CLI_CONFIG_FILE=<dir>/terraformrc` |
| quay.io, ghcr.io and Alpine's package mirror are blocked | the `cdc-connect` and `cdc-connect-strimzi` images cannot be built; CI builds them |
| Docker Hub and Maven Central answer 429 | wait, or reuse what is there; never remove a checksum to get past it |
| Two starts of the services at once broke Docker's socket before | the script takes a lock now; still, let one agent manage the services |
| `gh pr` and `gh issue` are refused, because they use GraphQL | `gh api repos/OWNER/REPO/...`, for example `gh api repos/OWNER/REPO/pulls` |
| Little disk (the Spark images are 2.6 GB each) | `docker builder prune -f`; keep virtual environments and Cargo targets outside the repository |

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
5. Merging is the decision of the owner or of the [delegate](.claude/agents/owner-delegate.md), and never of the agent that wrote the change.

## Commands

```bash
scripts/dev-services.sh up                      # PostgreSQL, MySQL, Docker for integration tests
make components                                 # registry: name -> folder
make lint test-unit                             # every component (KEEP_GOING=0 to stop early)
make test-unit COMPONENTS="airflow cdc"         # some components, by name or folder; a misspelled name stops with an error
make -C <component> test-integration            # one component
make check-docs                                 # links, commands and diagrams in the docs
pre-commit install                              # optional hooks (.pre-commit-config.yaml)
```

Airflow DAG tests against the real runtime need its venv: `make -C airflow airflow-venv`
(or `AIRFLOW_VENV=<path>`).

## Where things are

| You change | Also check |
|-----------|-----------|
| a processor | its spec, the other engines of that layer, `processors/silver_conformance/` (silver), the image name in RUNTIME_CONTRACT.md |
| `cdc/` | `k8s/charts/kafka`, `k8s/charts/cdc-applier`, `airflow/dags/domains/commerce/cdc_*.yaml` |
| a pipeline YAML | `make -C airflow check-pipelines FILE=...` says what is wrong in seconds; `tests/dag_factory/` (`make -C airflow test-unit test-integration`) |
| a chart | `k8s/RUNTIME_CONTRACT.md`, `terraform/modules/platform`, helm-unittest in the chart |
| Terraform | `make -C terraform lint test-unit`, the charts' values-aws.yaml |
| CI | `ci/components.toml`, `make -C ci lint test-unit` |
