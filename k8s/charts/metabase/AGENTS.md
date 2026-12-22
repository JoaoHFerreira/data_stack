# AGENTS.md — k8s/charts/metabase

Metabase (BI) with its application DB: a local Postgres StatefulSet, or external (RDS) through Secret `appDb.external.existingSecret` (keys host, port, dbname, user, password); optional Ingress and PDB; NetworkPolicy opening port 3000.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/metabase.yaml` — app DB (local), Service, Deployment, PDB, Ingress, NetworkPolicy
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
  `appVersion` in `Chart.yaml` and the image of `metabase/docker-compose.yml`. Dependabot proposes each
  one separately; merge them as one change.

## Gotchas

Metabase needs a writable root filesystem (plugins, H2 temp); everything else is restricted. Data sources: `db-*` ConfigMaps and `*-bronze-reader` Secrets exist in `bi`.
