# CI/CD of the data stack

GitHub Actions builds, tests, publishes and deploys every component of the stack the same
way, through the [component contract](../docs/component-contract.md): CI only ever runs
`make -C <component> lint | test-unit | test-integration | image | test-image`. This folder holds the
logic (registry, scripts, services, tests); [`.github/`](../.github) holds the workflows
and composite actions that call it.

Contents: [Pipelines](#pipelines) · [Jobs per component](#jobs-per-component) ·
[Required checks](#required-checks) · [Protecting main](#protecting-main) · [GitHub settings](#github-settings-to-configure) ·
[Images and tags](#images-and-tags) · [Releasing](#releasing) ·
[Adding a component](#adding-a-component) · [Running locally](#running-locally) ·
[Debugging](#re-running-and-debugging) · [Cost and time](#cost-and-time)

## Pipelines

### Pull request (and merge queue, push to main, nightly)

```mermaid
flowchart LR
    PR[pull_request / merge_group / push] --> CH["changes<br/>changed_components.py<br/>(ci/components.toml)"]
    CH -->|matrix of affected components| C["component (x N)<br/>_component.yml"]
    C --> T["test<br/>lint, test-unit, then<br/>test-integration + test-services.sh"] & IM["image<br/>buildx + GHA cache + Trivy<br/>+ test-image"]
    CH -->|airflow affected| AF["airflow<br/>Airflow 2.11.0 / Py 3.12"]
    PR --> DC[docs<br/>check_docs.py, always]
    PR --> HY[hygiene<br/>check_ignored.py, always]
    CH -->|terraform affected, same-repo PR| TP["terraform-plan<br/>OIDC, aws-dev, PR comment"]
    C & AF & TP & DC & HY --> OK{{ci-success}}
```

A change to `.github/**`, `ci/components.toml`, `ci/scripts/**`, `ci/services/**` or
`docs/component-contract.md` runs **everything**; Markdown-only changes run only
`docs`, which runs on every change (the `ci` component still lints `.github/`).

Which runs wait or stop: a newer push to a pull request cancels its older run. On `main` one push runs at a
time and is never cancelled, but GitHub drops a waiting run when a newer push arrives. A push to `main`
therefore runs every component changed since the last **successful** push run of CI, not since the push
before it (`last-successful-run.sh`, as CD does); if GitHub does not answer, it runs everything. Nightly and
manual runs have a group of their own, so they never replace a waiting push.

### Main (CD)

```mermaid
flowchart LR
    M[push to main] --> CH[changes<br/>--images-only]
    CH --> P["publish (x N)<br/>_publish.yml"]
    P --> B[make image] --> T[Trivy: fail on fixable CRITICAL] --> TI[make test-image] --> G["push GHCR<br/>:&lt;sha&gt; :main"] --> A[provenance attestation]
    P --> D["deploy aws-dev<br/>_terraform.yml: plan, promote to ECR, apply, smoke"]
    D --> PP["deploy aws-prod<br/>same, waits for reviewers"]
```

### Release (tag `<component>/vX.Y.Z`)

```mermaid
flowchart LR
    TAG["tag duckdb-bronze/v1.4.0"] --> R["resolve<br/>release_info.py: on main? version file matches?"]
    R --> P["publish (release)<br/>no cache, Trivy, test-image, GHCR :1.4.0 :1.4 :1 :latest"]
    P --> S[provenance + SBOM attestations<br/>cosign keyless if COSIGN_SIGN=true]
    S --> GR[GitHub Release + SBOM assets]
```

Deployments pin **one tag for every chart: the commit SHA** (`-var image_tag=<sha>` of
`terraform/envs/aws-<env>`, which installs the Helm releases). To deploy a released
version of one image, set `IMAGE_TAGS_JSON` (e.g. `{"cdc-applier":"1.2.0"}`), which becomes
`-var image_tags=…` and wins over `image_tag` for that image. Before applying, the deploy
job copies every image into the environment's ECR **by digest** (`promote-images.sh`):
`ghcr/<image>:<sha>` when that commit rebuilt it, else `ghcr/<image>:main`. A deploy
therefore always converges the whole stack. CD builds every image that changed since its last
**successful** run, so a run that failed or was superseded in the queue loses nothing.
`deploy.yml` (manual) redeploys any existing tag: that is the rollback.

## Workflows

| File | Trigger | Does |
|------|---------|------|
| `ci.yml` | PR, merge queue, push main, weekdays 04:23 UTC, manual (`components`) | docs, hygiene (no tracked file is ignored by `.gitignore`); changes → component matrix, airflow, terraform-plan → `ci-success` |
| `cd.yml` | push main, manual | publish the images changed since the last successful run (`<sha>`, `main`) → deploy aws-dev → aws-prod (approval) |
| `release.yml` | tag `<component>/vX.Y.Z[-pre]` | semver images, SBOM, provenance, cosign, GitHub Release |
| `deploy.yml` | manual (environment, image-tag) | plan + apply one environment (rollback) |
| `chart-images.yml` | Mondays, manual | fails when a chart image with a date tag has a newer one ([why](../k8s/README.md#upgrades)) |
| `_component.yml` | `workflow_call` | lint, test-unit, test-integration, image of one component |
| `_airflow.yml` | `workflow_call` | DAG factory on Airflow 2.11.0 / Python 3.12 with constraints |
| `_publish.yml` | `workflow_call` | build, scan, test (`make test-image`), push, attest one component's images; only what was tested is pushed |
| `_terraform.yml` | `workflow_call` | plan (PR comment) / plan + promote + apply + smoke of `aws-<env>` |

## Jobs per component

`ci/components.toml` declares each component's folder, toolchains, integration services,
images and extra trigger paths. Each affected component gets one job, and a second one if it has images:

| Job | Runs | Notes |
|-----|------|-------|
| `<name> / test` | `make lint`, `make test-unit`, `make test-integration`, a step each | after `setup-component` installs the declared toolchains. Unit tests also run after a failed lint; the integration tests run when both passed. Services from `ci/scripts/test-services.sh` start only then; logs on failure. Each step has its own timeout, `test-integration` the one of the component |
| `<name> / image` | `make image` via `build-images.sh`, then `make test-image` | only if `images` is set; buildx + GHA cache (read; [written by runs of `main`](AGENTS.md#gotchas)), `--load`, Trivy; the services of `test-integration`, on the images just built |

The targets share a job because GitHub runs at most 20 jobs of this account at a time, and each job starts a
machine and installs the toolchains again. The page of the run says which target failed; the step has its name.

Integration services (identical locally, in CI and under `act`; see
`ci/services/compose.yaml`): **postgres:16** with `wal_level=logical`,
`max_replication_slots=20`, `max_wal_senders=20`; **mysql:8.0** with `--server-id=1
--log-bin=mysql-bin --binlog-format=ROW --binlog-row-image=FULL --gtid-mode=ON
--enforce-gtid-consistency=ON`, user `test` with `ALL PRIVILEGES ON *.*`; **S3** via
moto (`TEST_S3_ENDPOINT`, keys `test`/`test`). They are started by a script rather than
`services:` because GitHub service containers cannot pass server arguments; the script
verifies `wal_level`, GTID and binlog settings before tests run.

Specials, all in the integration step of the `test` job: `silver-conformance` builds the three silver engines and compares them;
a missing engine fails it. The Airflow component's `test-unit` covers Python 3.12 and its
`test-integration` runs `airflow dags list-import-errors` inside `apache/airflow:2.11.0`;
`airflow / dag-factory (Airflow 2.11.0, Python 3.12)` runs the full factory tests with the
official constraints. `k8s` runs the kind smoke test
(`k8s/scripts/kind-smoke.sh`); `terraform` applies `envs/local` on kind.
`e2e` runs the commands of the [demo](../docs/demo.md) on kind and checks the data
of `commerce__lake_daily`, also in SQL, on the dashboard and through the data portal ([e2e/README.md](../e2e/README.md)). `e2e-cdc` runs CDC on kind, from both databases to
Delta silver, and the observability chart ([e2e/cdc/README.md](../e2e/cdc/README.md)). `e2e-observability`
installs the observability chart next to both, breaks something and waits for the alerts
([e2e/observability/README.md](../e2e/observability/README.md)). `terraform`, `k8s` and the three `e2e` components install their own pinned tools (`make tools`).

## Required checks

Branch protection needs **one** check: `ci-success`. It depends on every CI job, runs with
`if: always()`, and fails if any job failed, was cancelled, or was skipped without a reason: `ci_success.py`
compares each skipped job with what the `changes` job found. Only `terraform-plan` may always be skipped
(no AWS account, or a fork).

## Protecting main

The repository rulesets are files in `ci/rulesets/`. Committing them changes nothing on GitHub:
an admin applies them.

| Ruleset | Rules | Who can bypass |
|---------|-------|----------------|
| `main` (default branch) | changes arrive by pull request (squash or merge commit), review threads resolved, `ci-success` passed; no deletion, no force push. No approval needed | nobody, admins included |
| `release-tags` (`*/v*`) | a tag cannot be moved or deleted; creating one is free | repository admins |

`main` asks for no approval because GitHub does not let authors approve their own pull request:
with one maintainer, one required approval would block every merge.

**Apply** (needs `jq` and a `gh` login with admin rights on the repository; run it from an
up-to-date `main`, and again after editing a ruleset). Rulesets are matched by name, so a second
run updates instead of duplicating. The dry run only reads:

```bash
ci/scripts/apply-rulesets.sh OWNER/REPO --dry-run
ci/scripts/apply-rulesets.sh OWNER/REPO
```

**Check** what GitHub enforces, then look at a pull request: `ci-success` is marked *Required*.

```bash
gh api repos/OWNER/REPO/rulesets --jq '.[] | "\(.id) \(.name) \(.enforcement)"'
gh api repos/OWNER/REPO/rules/branches/main --jq '.[].type'
```

**Undo**: in *Settings → Rules → Rulesets* set a ruleset to *Disabled* (the next apply enables it
again), or delete it with the id from the first command above. This is also the way out if a
broken CI blocks its own fix: disable, merge, apply again.

```bash
gh api --method DELETE repos/OWNER/REPO/rulesets/ID
```

**When a second maintainer joins**:

1. Give them write access, and add their login to [CODEOWNERS](../.github/CODEOWNERS).
2. In `rulesets/main.json` set `required_approving_review_count` to `1` and
   `require_last_push_approval` to `true`; set `require_code_owner_review` to `true` only if the
   approval must come from a code owner.
3. Change `tests/test_rulesets.py`, which holds the single maintainer rules, in the same pull
   request.
4. Apply the rulesets again after the merge. From then on every pull request, Dependabot's
   included, needs an approval from someone other than its author.

## GitHub settings to configure

No secrets: AWS is reached through GitHub OIDC with the roles `terraform/envs/bootstrap`
creates (`data-stack-<env>-gha-terraform-plan`, `-gha-terraform-apply`, `-gha-ecr-push`).

| Repository **variable** | Example | Used by |
|-------------------------|---------|---------|
| `AWS_DEV_ACCOUNT_ID` | `123456789012` | enables terraform-plan and deploy aws-dev (role ARNs are built from it) |
| `AWS_PROD_ACCOUNT_ID` | `210987654321` | enables deploy aws-prod |
| `AWS_REGION` | `us-east-1` (default) | all AWS steps |
| `TF_STATE_BUCKET` | bootstrap output `state_bucket` | `terraform init` backend |
| `TF_STATE_KMS_KEY_ARN` | bootstrap output | backend `kms_key_id` (optional) |
| `PROD_RUNNER_LABEL` | `aws-prod-vpc` | runner inside the prod VPC (private EKS endpoint); default `ubuntu-24.04` |
| `SMOKE_DAG_ID` | `smoke__ping` | post-deploy smoke test triggers this DAG (optional) |
| `COSIGN_SIGN` | `true` | keyless cosign signatures on releases (public Rekor log; off by default) |

| **Environment** | Protection | Why |
|-----------------|------------|-----|
| `aws-dev` | none (optionally: deployment branches = `main`) | the apply role trusts `environment:aws-dev` only |
| `aws-prod` | **required reviewers**, deployment branches = `main` | the apply role trusts `environment:aws-prod`; reviewers read the plan in the plan job's summary first. Self-review is not prevented: with one maintainer the deploy starts from that maintainer's push, so prevention would leave nobody to approve it. Turn it on with a second maintainer |

Also: *Settings → Actions → General*: workflow permissions "Read repository contents";
allow GitHub Actions to create PRs: off. *Packages*: GHCR packages inherit repository
access (link them on first push). Dependabot alerts and security updates: on.

## Images and tags

`ghcr.io/<owner>/data-stack/<image>` (lowercase owner), image names fixed by the contract.

| When | Tags |
|------|------|
| PR | built and scanned locally, never pushed |
| main | `<sha>` (immutable), `main` (moving) |
| release `<c>/vX.Y.Z` | `X.Y.Z`; plus `X.Y`, `X`, `latest` when it is the highest release of that line; pre-releases only `X.Y.Z-pre` |
| ECR (`<account>.dkr.ecr.<region>.amazonaws.com/data-stack-<env>/<image>`) | `<sha>` copied by digest at deploy time |

Verify an image: `gh attestation verify oci://ghcr.io/<owner>/data-stack/duckdb-bronze:1.4.0 --repo <owner>/<repo>`.

## Releasing

Per-component tags (`duckdb-bronze/v1.4.0`, `cdc/v2.0.0-rc.1`) rather than one `vX.Y.Z`:
components ship independent images on independent cadences, pipelines pin image versions
per task, and a stack-wide version would re-tag unchanged images and make semver
meaningless. Steps: bump the component's version file (`pyproject.toml` / `Cargo.toml`)
in a PR, merge, then `git tag duckdb-bronze/v1.4.0 <merge-commit> && git push origin duckdb-bronze/v1.4.0`.
The release fails if the commit is not on `main` or the version file disagrees.

## Adding a component

1. Follow the contract: a `Makefile` with the five targets (and `test-image` if it has images), README.md,
   AGENTS.md.
2. Add a `[components.<name>]` entry to `ci/components.toml` (path, toolchains, services,
   images, extra paths, `depends_on`).
3. `make -C ci test-unit`: the registry tests fail if a folder with a contract Makefile is
   missing from the registry or a registered folder lacks a target.

A new image also needs its ECR repository (`images` in `terraform/modules/registry`), its name in
[RUNTIME_CONTRACT.md](../k8s/RUNTIME_CONTRACT.md), section 8 and, if a chart runs it, its tag in
`terraform/modules/platform`. `test_image_names.py` compares these lists, and fails when a chart names an
image of ours that no component builds.

Nothing else: no workflow changes. A new toolchain means a composite action in
`.github/actions/` plus a line in `setup-component`. The `docker` toolchain gives a job buildx, the
image caches and enough free disk.

## Running locally

```bash
make -C ci lint test-unit                  # actionlint, shellcheck, yamllint, zizmor, ruff, flake8; pytest + node --test
make -C ci test-integration                # real Docker: services up, verified, down
python3 ci/scripts/changed_components.py --base origin/main --head HEAD   # what CI would run
eval "$(ci/scripts/test-services.sh up postgres mysql s3 | sed 's/^/export /')"
make -C processors/duckdb/bronze test-integration
ci/scripts/test-services.sh down
make -C ci act-lint                        # the `changes` job of ci.yml under act
```

The root `make lint COMPONENTS=…` checks every name first: an unknown name stops with `… is not a component. Did you mean …?`
(`ci/scripts/resolve_components.py`, the names of `components.toml`).

`test-services.sh` publishes the ports 5432, 3306 and 5000. When they are taken, or for a second set next to the
first, set `TEST_PG_PORT`, `TEST_MYSQL_PORT`, `TEST_S3_PORT` and another compose project in `TEST_SERVICES_PROJECT`,
for `up` and for `down`. It waits `TEST_SERVICES_TIMEOUT` seconds (300) for the services to be healthy.

`smoke-test.sh`, which runs after a deployment, looks at the namespaces in `SMOKE_NAMESPACES` and gives each rollout,
and the DAG in `SMOKE_DAG_ID`, `SMOKE_TIMEOUT` seconds; the defaults are at the top of the script.

## Re-running and debugging

- *Re-run failed jobs* re-runs only the failed matrix legs; `ci-success` re-evaluates.
- *Run workflow* on CI with `components=duckdb-bronze,cdc` runs exactly those.
- The `changes` job summary lists each component and why it ran (`reason`).
- Integration failures print the service logs (`test-services.sh logs`) in the job.
- `ACTIONS_STEP_DEBUG=true` (repository secret or re-run with debug logging) for verbose steps.

## Cost and time

Path filters keep a typical PR to one or two components (~5–15 min wall time, one or two jobs each).
All runs together share the 20 jobs that GitHub runs at a time for this account: with several pull requests
open, the minutes of all jobs decide how long each one waits, more than the slowest job. Biggest costs: Spark/Rust/cdc integration and the
kind tests (Docker-heavy, 10–30 min; `e2e` more when it cannot use the image caches); image builds are cached per component (GHA
cache, `mode=max`, written by runs of `main` within [one size limit for all caches](AGENTS.md#gotchas)). The weekday full run catches drift. Releases
build without cache on purpose.
