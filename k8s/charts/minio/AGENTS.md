# AGENTS.md — k8s/charts/minio

Local S3 lake: single-node MinIO StatefulSet (non-root, read-only root fs) and a post-install Job creating `buckets` (default `lake`). Local only: `values-aws.yaml` sets `enabled: false` and renders nothing.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/minio.yaml` — SA, root and reader Secrets, Service `minio` (9000/9001), StatefulSet, bucket Job, NetworkPolicy
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

- `files/read-only-policy.json` — rights of the reader user; `__BUCKET__` is filled in per bucket. The portal's
  integration tests (`portal/server/integration/test_lake.py`) create a user from the same file and check that
  it cannot write or read `quarantine/`. `test_run_records.py` there checks that of `_runs/` it reads only `silver/`.

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/minio
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.

## Decisions

- **The reader user never gets a write action, nor `quarantine/`** (rejected rows). A new prefix that the
  portal reads is added to the policy file. The bucket Job creates user and policy on each upgrade, so
  changes apply; a user that was removed from the values stays in MinIO.
- **Images: Pigsty's community build** (`pgsty/minio`, `pgsty/mc` on Docker Hub), not official
  ones. MinIO stopped publishing free images: `minio/minio` is gone from Docker Hub and quay.io
  answers `unauthorized`. Approved by the owner on 2026-12-21 for local and CI use only; AWS
  uses S3. Pin a `RELEASE.*` tag, never `latest`.
- The two tags are written in `values.yaml` (`image.tag`, `client.image.tag`) and in
  `k8s/scripts/kind-smoke.sh` (which preloads them into kind): change them together. They are also in
  `portal/server/integration/test_lake.py`. Dependabot cannot compare these date tags;
  `.github/workflows/chart-images.yml` tells about newer ones.

## Gotchas

Keys must match `lake.credentials` of pipeline-runtime (both default to `minioadmin` / `minioadmin-dev-only`). Console: `kubectl -n lake port-forward svc/minio 9001`.
