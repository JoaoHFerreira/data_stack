# AGENTS.md — k8s/charts/processor-job

Developer convenience: run any processor image once as a Job with the runtime contract (service account, `lake-config`, optional `lake-s3-credentials`, Secret keys as env, optional job file at /jobs), the same way Airflow's `kubernetes_pod` runs it.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/job.yaml` — optional job-file ConfigMap + Job
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/processor-job
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.

## Gotchas

Uninstall the release to run it again (Jobs are immutable). `ttlSecondsAfterFinished` removes the Job after a day.
