#!/usr/bin/env bash
# Post-deploy smoke test of an environment (after terraform apply, AWS credentials set).
#   1. kubeconfig for the env's EKS cluster (terraform output cluster_name);
#   2. every Deployment/StatefulSet in the stack namespaces is rolled out;
#   3. with SMOKE_DAG_ID set: trigger that DAG through the scheduler and wait for success.
set -euo pipefail
TF_DIR="${TF_DIR:-terraform/envs/aws-${TF_ENV:?}}"
NAMESPACES="${SMOKE_NAMESPACES:-airflow cdc sources data-pipelines}"
TIMEOUT="${SMOKE_TIMEOUT:-600}"

cluster="$(terraform -chdir="${TF_DIR}" output -raw cluster_name)"
aws eks update-kubeconfig --name "${cluster}" --region "${AWS_REGION:-us-east-1}" >/dev/null

for ns in ${NAMESPACES}; do
  for kind in deployment statefulset; do
    for obj in $(kubectl -n "${ns}" get "${kind}" -o name 2>/dev/null); do
      kubectl -n "${ns}" rollout status "${obj}" --timeout="${TIMEOUT}s"
    done
  done
done

if [[ -n "${SMOKE_DAG_ID:-}" ]]; then
  run_id="ci-smoke-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
  af() { kubectl -n airflow exec deploy/airflow-scheduler -- airflow "$@"; }
  af dags unpause "${SMOKE_DAG_ID}" >/dev/null
  af dags trigger "${SMOKE_DAG_ID}" --run-id "${run_id}" >/dev/null
  deadline=$((SECONDS + TIMEOUT))
  while ((SECONDS < deadline)); do
    state="$(af dags state "${SMOKE_DAG_ID}" "${run_id}" 2>/dev/null | tail -n1 | tr -d '[:space:]')"
    case "${state}" in
      success) echo "smoke: ${SMOKE_DAG_ID} ${run_id} succeeded"; exit 0 ;;
      failed) echo "::error title=smoke test::DAG ${SMOKE_DAG_ID} run ${run_id} failed"; exit 1 ;;
    esac
    sleep 15
  done
  echo "::error title=smoke test::DAG ${SMOKE_DAG_ID} run ${run_id} did not finish in ${TIMEOUT}s"
  exit 1
fi
echo "smoke: workloads rolled out (set the SMOKE_DAG_ID variable to also run a DAG)"
