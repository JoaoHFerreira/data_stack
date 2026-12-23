# AGENTS.md — .github/

For AI coding agents. Logic and full docs live in [../ci/](../ci/AGENTS.md); read that first.

## Layout

```
.github/
├── workflows/
│   ├── ci.yml            # entry: docs; hygiene; changes -> component (matrix) / airflow / terraform-plan -> ci-success
│   ├── cd.yml            # entry: push main -> publish (matrix, --images-only) -> deploy-dev -> deploy-prod
│   ├── release.yml       # entry: tag <component>/vX.Y.Z -> resolve -> publish(release) -> GitHub Release
│   ├── chart-images.yml  # entry: weekly, fails when a chart image with a date tag has a newer one
│   ├── deploy.yml        # entry: manual deploy/rollback of one environment
│   ├── _component.yml    # reusable: one component: `test` (lint, test-unit, test-integration) and `image` (+ test-image)
│   ├── _airflow.yml      # reusable: DAG factory on Airflow 2.11.0 / Python 3.12
│   ├── _publish.yml      # reusable: build, Trivy, test-image, push GHCR, attest (+SBOM, cosign on release)
│   └── _terraform.yml    # reusable: plan (+PR comment) / plan -> approval -> promote -> apply -> smoke
├── actions/
│   ├── setup-component/      # meta: installs the toolchains listed in components.toml (`docker`: buildx + free disk if needed)
│   ├── setup-python-uv/      # uv (pinned) + cache + Python from .python-version
│   ├── setup-rust/           # rustup (rust-toolchain.toml or stable) + rust-cache
│   ├── setup-java-spark/     # Temurin + cache of <component>/.jars, keyed by jars.lock (no restore-keys)
│   ├── setup-terraform/      # make -C terraform tools (+cache)
│   ├── setup-helm-tools/     # make -C k8s tools (+cache)
│   ├── setup-docker-build/   # buildx (docker-container) + GHA cache runtime env
│   ├── start-test-services/  # ci/scripts/test-services.sh up --github-env
│   └── scan-image/           # Trivy, fail on fixable CRITICAL, ci/trivyignore
├── dependabot.yml        # actions, uv, npm, cargo, docker, docker-compose, terraform, helm; 7-day cooldown
├── CODEOWNERS            # the maintainer; asks for review, does not require it
├── pull_request_template.md, ISSUE_TEMPLATE/
├── actionlint.yaml       # known repository variables
└── zizmor.yml            # zizmor config (hash-pin policy, self-repository off)
```

## Validate

```bash
make -C ci lint test-unit
```

## Conventions

- `pull_request_template.md` implements the PR rule of the root [AGENTS.md](../AGENTS.md#pull-requests)
  (What, Why, Reference docs, checks). Change the rule and the template together.
- File names: entry workflows plain (`ci.yml`), reusable ones `_name.yml`. Job ids kebab-case;
  matrix legs are named after the component so checks read `<component> / test` and `<component> / image`.
- Top-level `permissions: {}` (entry) or `contents: read` (reusable); each job widens only what it needs.
- `concurrency`: CI cancels superseded PR runs, never one on `main`; CD/release/apply never cancel in progress.
- Every `actions/checkout` has `persist-credentials: false`.
- Pull requests restore caches and do not save them ([the size limit](../ci/AGENTS.md#gotchas); tested).
- Values reach shell through `env:`, never `${{ }}` inside `run:` (tested).
- New job in ci.yml → add it to `ci-success.needs`, and to `--require` or `--expect` there (tested).
- Deploy jobs use GitHub Environments `aws-dev` / `aws-prod`; the apply roles trust only them.

## Gotchas

- `inputs` is empty in the post steps of our nested composite actions, so an `actions/cache` path must not use it: the
  cache would silently save nothing (tested). After changing a cache, look for `Cache saved` in the job log and
  for a hit in the next run.
- Each job has its own Docker credentials: a job that pushes to GHCR, attestations included
  (`push-to-registry`), logs in itself, before those steps (tested).
- `services:` is not used: service containers cannot take server arguments (WAL/GTID flags).
- `vars[format('AWS_{0}_ACCOUNT_ID', inputs.environment)]` relies on case-insensitive lookup.
- Fork PRs get no terraform plan (no OIDC token for forks).
- Images reach ECR through deploy-time promotion on main, not from tag workflows. The ECR push
  role also trusts release tags (`refs/tags/v*`, `refs/tags/*/v*`).
