# AGENTS.md — k8s/charts/pipeline-runtime

Namespaces, service accounts (IRSA), Airflow RBAC, `lake-config`, optional `lake-s3-credentials`, ResourceQuota/LimitRange and default-deny NetworkPolicies: sections 1-4 of RUNTIME_CONTRACT.md. **Install first**, in any namespace (`default`).

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/namespaces.yaml` — the contract namespaces with PSA labels and keep policy
- `templates/serviceaccounts.yaml` — one SA per runtime role, IRSA annotation from `roleArn`
- `templates/rbac.yaml` — Role/RoleBinding `airflow-pod-launcher` in each of `rbac.namespaces` (data-pipelines, cdc)
- `templates/lake-config.yaml` — `lake-config` ConfigMap (+ `lake-s3-credentials`) per namespace
- `templates/column-check.yaml` — ConfigMap `column-check`: `analytics/jobs/check_columns.py` and the silver definitions as JSON
- `files/` — links to `analytics/`, not copies (`analytics/tests/unit/test_chart_files.py`)
- `templates/quota.yaml` — ResourceQuota + LimitRange of data-pipelines
- `templates/networkpolicies.yaml` — default-deny-ingress + allow-same-namespace
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/pipeline-runtime
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.

## Gotchas

- The LimitRange gives a pod without `resources` in data-pipelines small defaults, and the quota counts all pods
  there. A pod that asks for more than is left is refused by the API (`exceeded quota`), not queued. The namespace
  `cdc` has neither.
- `column-check` holds the definitions of silver only: gold tables are not checked by that task.
- A chart cannot read files outside its folder, so `files/` has links; Helm says `found symbolic link in path`, which
  is no problem.

Terraform passes `serviceAccounts.<name>.roleArn`, `lake.bucket`, `lake.region` (yamlencode). Uninstalling keeps namespaces (`namespaces.keep`).
