# AGENTS.md — ci/

For AI coding agents. Human docs: [README.md](README.md). Workflows: [../.github/AGENTS.md](../.github/AGENTS.md).

## Purpose

CI/CD logic of the data stack: the component registry, the change detector that builds the
CI matrix, release/aggregation/deploy scripts, the integration-test services, and tests for
all of it. `ci/` is itself a contract component (`make -C ci lint test-unit ...`).

## Layout

```
ci/
├── AGENTS.md / README.md
├── Makefile                   # tools lint test-unit test-integration image clean act-lint
├── components.toml            # THE registry: components, paths, toolchains, services, images, groups
├── pyproject.toml / uv.lock   # dev tools: pytest, ruff, yamllint, zizmor, pyyaml (scripts use stdlib only)
├── yamllint.yaml              # yamllint config for .github/ and ci/
├── (../.pre-commit-config.yaml) optional hooks at the repository root (pre-commit install)
├── trivyignore                # Trivy exceptions, each with exp: date and reason
├── rulesets/main.json         # branch ruleset: PR, no approval, required check ci-success
├── rulesets/release-tags.json # tags */v* immutable (admins can bypass)
├── services/compose.yaml      # postgres:16 (logical WAL), mysql:8.0 (ROW+GTID), moto S3
├── scripts/
│   ├── check_docs.py          # links, anchors, make commands, README/AGENTS.md of each component and of DOC_FOLDERS, names in file maps, every component named in llms.txt (by its path or a folder above it), Mermaid pitfalls
│   ├── check_ignored.py       # no tracked file is ignored by .gitignore (git ls-files -ci); the ci.yml `hygiene` job
│   ├── registry.py            # load/validate components.toml; glob matching (last match wins)
│   ├── resolve_components.py  # root Makefile: COMPONENTS (names or folders) -> name=path; an unknown name or an empty list exits 1
│   ├── changed_components.py  # diff/event -> matrix, names, groups, images (CI + CD)
│   ├── release_info.py        # tag <component>/vX.Y.Z -> component, version, image tags
│   ├── ci_success.py          # aggregates toJSON(needs) into the single required check; a skipped job needs a reason
│   ├── newer_image_tags.py    # newer tags of the chart images that Dependabot cannot compare (stdlib, changes nothing)
│   ├── image_list.py          # every registered image name (deploy promotion)
│   ├── test-services.sh       # up/env/down/logs of the integration services (CI and local)
│   ├── build-images.sh        # make image + discovery of the built images + declared-image check; outputs registry and tag
│   ├── last-successful-run.sh # commit of the last successful push run of a workflow: CI on main and CD start from there
│   ├── test-images.sh         # make test-image on the images to publish; fails if one was replaced meanwhile
│   ├── publish-images.sh      # tag + push to registries (with retries), emits {image,name,digest} subjects
│   ├── promote-images.sh      # copy GHCR images by digest into an env's ECR
│   ├── terraform-env.sh       # init (backend.hcl from vars) / plan / apply of envs/aws-<env>
│   ├── plan-comment.js        # upsert the terraform plan PR comment (github-script)
│   ├── smoke-test.sh          # post-deploy: rollouts + optional DAG run
│   ├── install-tools.sh       # pinned, checksummed actionlint / shellcheck / act -> ci/.bin
│   └── apply-rulesets.sh      # gh api: create/update rulesets, --dry-run (admins only; never in CI)
└── tests/                     # pytest (+ plan-comment.test.js for node --test)
    ├── test_registry.py       # globbing, validation, every Makefile registered + contract targets
    ├── test_resolve_components.py  # root COMPONENTS: names, folders, unknown or empty lists stop make before a target runs
    ├── test_changed_components.py, test_release_info.py, test_ci_success.py
    ├── test_check_docs.py     # check_docs.py on a fake repository and on this one
    ├── test_check_ignored.py  # check_ignored.py on small git repositories, and on this one
    ├── test_image_names.py    # images of the charts, Terraform, RUNTIME_CONTRACT.md and `make image` = `images` in components.toml
    ├── test_dependabot.py     # dependabot.yml watches every uv project and can reach every chart repository
    ├── test_chart_images.py   # every chart image of others is watched by Dependabot or newer_image_tags.py
    ├── test_shell_scripts.py  # the .sh scripts against fake docker/make/terraform on PATH
    ├── test_metabase_version.py  # Compose file and chart run one fixed Metabase tag
    ├── test_kind_cluster.py   # k8s/kind/cluster.yaml and Terraform's local_cluster describe one kind cluster
    ├── test_rulesets.py       # main: no approval (one maintainer), ci-success required and reported
    ├── test_ci_strict.py      # ci.yml and _component.yml cannot pass a part that did not run; weaker copies must be found
    ├── test_workflows.py      # policy: SHA pins, permissions, timeouts, concurrency, ci-success needs
    └── test_test_services_docker.py  # real Docker (make test-integration only)
```

## Commands (exact)

```bash
make -C ci lint              # actionlint+shellcheck (run: blocks), shellcheck ci/scripts and scripts/, yamllint, zizmor, ruff + flake8 (docs/code-style.md), registry load
make -C ci test-unit         # pytest + node --test
make -C ci test-integration  # Docker: test-services up/verify/down on ports 25432/23306/25000
make -C ci act-lint          # act: ci.yml `changes` job
python3 ci/scripts/changed_components.py --files-from - <<< "processors/duckdb/bronze/x.py"
```

## Invariants — do not break

1. **The contract is the interface.** Workflows call `make -C <path> <target>` only; never
   component-specific commands in YAML. Component knowledge lives in `components.toml`.
2. **Scripts use the standard library** (Python >= 3.11, bash 3.2+): they run on a bare
   runner before any setup. Tests may use dev dependencies.
3. **`ci-success` needs every job of ci.yml**, and each job that can be skipped has a rule there (`--expect`:
   only when the change does not affect it). `test_ci_strict.py` holds these rules and the conditions of the
   steps: change it only together with a reason, and add the new way to go wrong to `BROKEN`.
4. **No static cloud keys.** AWS only through OIDC roles `data-stack-<env>-gha-*`.
5. **Every remote action pinned to a full SHA with `# vX.Y.Z`**; every job has
   `timeout-minutes` and explicit `permissions`; no `${{ }}` inside `run:` (use `env:`).
6. **Deploys converge**: one tag (commit SHA) for all images; never deploy only the
   images of one run.
7. Release builds never use a build cache.
8. Python in `scripts/` and `tests/` follows [docs/code-style.md](../docs/code-style.md):
   ruff config in `ci/pyproject.toml` (plus `RUF`, `PTH`), flake8 in `ci/.flake8`.
   `changed_components.py` selects through `ChangeDetector(registry, root).detect(...)`;
   an unknown base commit raises `DiffUnavailableError`.
9. **`main` can be merged by one maintainer**: no required approval, last-push approval or
   bypass ([README.md](README.md#protecting-main), tested). Renaming the `ci-success` job, or
   path-filtering ci.yml's `pull_request` trigger, leaves the required check pending for good.
   Editing `rulesets/` changes nothing on GitHub until an admin applies them.

## How to

- **Add a component**: entry in `components.toml`; `make -C ci test-unit` (the registry
  tests check folder/Makefile/targets both ways).
- **Add a toolchain**: composite action `.github/actions/setup-<x>/`, a step in
  `setup-component/action.yml`, the name in `TOOLCHAINS` (`registry.py`), docs.
- **Add a service**: `services/compose.yaml`, `KNOWN_SERVICES` + `env_lines` + init in
  `test-services.sh`, `SERVICES` in `registry.py`, the contract's table.
- **Bump an action**: let Dependabot do it, or resolve the tag's commit with
  `git ls-remote --tags https://github.com/<o>/<r>` (use the `^{}` line) and update SHA + comment.

## Gotchas

- GitHub cancels a queued run on `main` when a newer push arrives, and a failed run covers only part. So CI and CD
  compare with their last successful run (`last-successful-run.sh`), never with the previous push. After a red run
  on `main`, the next one therefore repeats its components until one is green.
- GHCR can answer `unknown blob` when several images are pushed at the same time (one image per run, seen twice).
  `publish-images.sh` retries; a push that never succeeds still fails the job and reports nothing to attest.
- `silver-conformance` builds the engines of other folders. `rust_workspace` names the Cargo workspace. rust-cache keys
  on job name + lockfile, which are the same as for `rust-silver`, so `setup-rust` adds the component's folder.
- One job for lint, unit and integration tests: the account runs 20 jobs at a time and a full run has more. Three jobs
  per component installed everything three times. Holding the `e2e` tests back until the `image` jobs are done,
  to share the images, saves one Rust build but makes each run take longer (estimated from measured job times).
- The `docker` toolchain removes the SDKs of the runner only when less than 50 GB are free: it takes one to three
  minutes, and the runners have had far more. A kind job without disk: look at `Free disk space` in its log.
- `ci` also runs for `metabase/**` and `k8s/charts/metabase/**`, so a pull request that changes the Metabase
  version in one place fails.
- Dependabot blocks hosts it does not know and says only "no update" in a run that may be green. `ci` runs for
  every `Chart.yaml`, so that `test_dependabot.py` refuses a chart repository missing from `registries`.
- Dependabot reports a `dependabot.yml` that it refuses only as its own check on a pull request, which is not
  part of `ci-success`, and then runs no update at all. After a change of the file, look at that check
  (`.github/dependabot.yml`), and at *Insights → Dependency graph → Dependabot* after the merge.
- `k8s` depends on `oltp-simulator`: its smoke test runs that image.
- The `image` job runs `make test-image` after the build, with the registry and tag that `build-images.sh` outputs:
  only that job has the images. A component with `images` needs the target (tested).
- CD and releases build again (`_publish.yml`), so the `build-push` job runs `test-image` too: after the Trivy scan,
  before the registry login, on the local images that `publish-images.sh` then tags and pushes. A separate job would
  build a third time. `test-images.sh` fails when an image ID changed during the tests. What the publish jobs must
  get from `cd.yml` and `release.yml` (`toolchains`, `services`) is tested in `test_workflows.py`, and that no
  component with images has an empty `test-image` in `test_registry.py`.
- `e2e` depends on every component its pipeline uses, so most changes run it. Its timeout covers building the Rust and
  Spark images without a cache.
- `e2e` and `e2e-cdc` are separate so that a change to batch does not run the CDC test, and the reverse. A chart, simulator
  change runs both and `e2e-observability`, and so does one to `e2e/scripts/kind-lib.sh`. A change to the demo
  (`e2e/demo/`) runs `e2e` and `e2e-cdc`, because each runs a part of it.
- `e2e-observability` also has its own component: a red one means monitoring, not CDC or batch. It needs one pipeline, so
  it names that file and not `airflow`.
- `ci` also runs when chart values, chart templates or Terraform's image lists change: `test_image_names.py` reads them.
  An image with `registry: ""` counts as ours, one without a `registry` key is of Docker Hub, as `ds.image`
  renders them.
- `test_kind_cluster.py` reads the `.tf` files with regular expressions, so that `ci` needs no Terraform. A block
  written in another way fails the test: update the expression.
- `scripts/newer_image_tags.py` (workflow `chart-images.yml`, weekly) watches the chart images with a date
  tag, which Dependabot cannot compare. It fails when there is a newer one, and when it could not look: it
  is not part of `ci-success`, so a new release of MinIO never blocks a pull request.
  `test_chart_images.py` refuses an image in a form that neither of the two watches.
- `terraform` has `depends_on = ["k8s"]`: its kind test installs the charts, so chart changes must run it.
- `die` inside `$(...)`/`<(...)` does not stop the script: `test-services.sh` fills a
  global array instead (there is a test for it).
- Path patterns: last match wins; `!**/*.md` in `defaults.paths` drops docs, a component's
  own `paths` comes after it and can re-include a file (e.g. `processors/BRONZE_JOB_SPEC.md`).
- Matrix outputs of reusable workflows collide between legs: per-image work (attestations)
  is a nested matrix inside `_publish.yml`, keyed on that job's own output.
- **All caches share one limit** of the repository (GitHub's default 10 GB): image layers, uv, Rust, jars, Trivy.
  Beyond it the least recently used entries are dropped, and a build then starts from nothing with no error: the
  log says `importing cache manifest` also when there is none, and no step is `CACHED` (`blob ... not found` when
  only some layers are gone). This happened when every pull request saved its own copies. So pull requests only
  read; runs of `main` write (tested in `test_workflows.py`): CD the image cache on a push, the CI `image` job on
  the weekday full run and a manual run, never on a push, where CD builds the same code and two builds that are
  not byte for byte equal would store their layers twice. The price: a pull request that changes a lock file or
  what an image installs (`Cargo.toml`, also a line that changes no dependency such as `license`, `Cargo.lock`,
  `requirements.txt`, the steps before the source is copied) builds that part again on each push. After the
  merge of such a change, so does every run that starts before CD on `main` has finished writing the new cache.
  A new cache needs the same rule. One full set of everything may still be larger than
  the limit; to see it, compare `CACHED` steps in the logs, or the list under Actions, Caches.
- A slow `image` job is not by itself a sign of the limit. In its log, look at the last stage (the runtime image):
  `CACHED` steps there mean that the cache was found, so look for the file of the first earlier step without
  `CACHED` that the change, or a merge shortly before, touched. A base image with a moving tag shows as another
  digest in the `FROM` line than in the log of a fast run.
- A miss of the image cache is silent, and `ignore-error` is not set: a failed export fails the publish job.
- Multi-image components share one GHA cache scope (last writer wins the index). In `cdc` the last one is
  `cdc-connect-strimzi`, so the checked Debezium download stays cached and `apk upgrade` of `cdc-connect` always runs.
- Under `act`, compose ports bind on the Docker host, not inside the job container:
  integration jobs need `--container-options --network=host`.
- `zizmor --offline` is used (no GitHub API in the sandbox); online audits run nowhere yet.
