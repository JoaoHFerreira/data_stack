# AGENTS.md — k8s/charts/cdc-applier

CDC applier (cdc/CDC_SPEC.md): one Deployment per job in continuous mode (1 replica, Recreate, 60 s grace), optional CronJobs for `--once` and `--maintenance`; job files from `jobs.<name>.spec` mounted at `/jobs/<name>.yaml`; env from `lake-config`, optional `lake-s3-credentials` and `kafka-config`; service account `cdc-applier` from pipeline-runtime.

## Files

- `Chart.yaml` — metadata; annotation `data-stack.io/namespace` = install namespace, `data-stack.io/layer` = layer label
- `values.yaml` / `values-local.yaml` / `values-aws.yaml` — defaults / kind / EKS
- `values.schema.json` — generated from values.yaml (top level strict); regenerate when adding a top-level key
- `templates/applier.yaml` — jobs ConfigMap, Deployments, CronJobs, optional SA, deny-ingress NetworkPolicy
- `templates/NOTES.txt` — post-install summary
- `tests/*_test.yaml` — helm-unittest suites

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/cdc-applier
make -C k8s lint
```

## Invariants

- Contract names (RUNTIME_CONTRACT.md) are fixed strings, not derived from the release name.
- Every pod: non-root, RuntimeDefault seccomp, no privilege escalation, capabilities dropped,
  resources set; use the `ds.*` helpers of `../common`.
- A new values switch needs a unit test for both branches, local and aws.
- A continuous job that is added or removed changes `cdc.applierJobs` in `../observability/values.yaml` too.

## Gotchas

Job paths carry the bucket (`s3://lake/...`) and the address of Kafka: Terraform replaces both as text
(`terraform/modules/platform`), so write them as they are now. No probes: the applier exits non-zero on fatal errors.
`metrics.enabled` opens port 9108 on the continuous Deployments, for the [observability
chart](../observability/README.md).
