# AGENTS.md — k8s/charts/metabase

Metabase (BI) with its application DB: a local Postgres StatefulSet, or external (RDS) through Secret `appDb.external.existingSecret` (keys host, port, dbname, user, password); optional Ingress and PDB; NetworkPolicy opening port 3000.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/metabase.yaml` — app DB (local), Service, Deployment, PDB, Ingress, NetworkPolicy
- `templates/gold.yaml` — with `gold.enabled`: the administrator's Secret, and the Job that connects Trino and publishes dashboards
- `files/dashboards`, `files/publish_dashboards.py` — **links** to [analytics/](../../../analytics/AGENTS.md); edit there
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/metabase
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.
- The Metabase version is pinned in three places that change together: `image.tag` in `values.yaml`,
  `appVersion` in `Chart.yaml` and the image of `metabase/docker-compose.yml`. The tag is a fixed open
  source release (`v0.` and three or four numbers); `.x` tags and `latest` move with every patch.
  `ci/tests/test_metabase_version.py` checks both. Dependabot proposes the Compose file and `values.yaml`
  separately and never `appVersion`: put all three in one pull request.
- Before merging a new version, start it on an application database of the old one, and measure its
  memory: CI starts Metabase only on an empty database (`analytics` and `e2e`). Keep the upgrade steps of [README.md](README.md#upgrade) true.
- `gold.enabled` stays false by default and on AWS: it needs the trino chart.
- The administrator's password is never in values. Helm makes it once and reads it back with `lookup`. `helm template`
  cannot read the cluster, so it shows a new password every time: never apply its output on an existing install.

## Gotchas

Metabase needs a writable root filesystem (plugins, H2 temp); everything else is restricted. It uses far
more memory than its Java heap (`javaOpts`): with a memory limit close to the heap it is OOM-killed while
starting. Raise the limit together with the heap. Data sources: `db-*` ConfigMaps and `*-bronze-reader` Secrets exist in `bi`.

Tried on 2026-12-28 from v0.66.1.1 to v0.66.2, with Postgres 16 and the memory of `values-local.yaml`: 27 s to start, two migrations, a saved question on a
dashboard still answers, 1.3 GiB of 2 GiB. The backup of before brought v0.66.1.1 back. That version also started on the migrated database
this time: do not count on it.
