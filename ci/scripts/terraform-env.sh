#!/usr/bin/env bash
# init | plan | apply of terraform/envs/aws-$TF_ENV in CI (see .github/workflows/_terraform.yml).
#
#   init   writes backend.hcl from TF_STATE_BUCKET / TF_STATE_KMS_KEY_ARN / AWS_REGION
#          (key <env>/terraform.tfstate: the CI roles may only touch <env>/*), builds the
#          chart dependencies (make -C k8s deps) and runs terraform init.
#   plan   terraform plan -out=tfplan (with -var image_tag=$IMAGE_TAG when set), writes the
#          readable plan to plan.txt and the job summary.
#   apply  terraform apply tfplan (the saved, reviewed plan; stale plans fail safely).
set -euo pipefail

: "${TF_ENV:?TF_ENV (dev|prod) is required}"
TF_DIR="${TF_DIR:-terraform/envs/aws-${TF_ENV}}"
tf() { terraform -chdir="${TF_DIR}" "$@"; }

case "${1:-}" in
  init)
    : "${TF_STATE_BUCKET:?set the repository variable TF_STATE_BUCKET (bootstrap output state_bucket)}"
    {
      echo "bucket       = \"${TF_STATE_BUCKET}\""
      echo "key          = \"${TF_ENV}/terraform.tfstate\""
      echo "region       = \"${AWS_REGION:-us-east-1}\""
      echo "encrypt      = true"
      [[ -n "${TF_STATE_KMS_KEY_ARN:-}" ]] && echo "kms_key_id   = \"${TF_STATE_KMS_KEY_ARN}\""
      echo "use_lockfile = true"
    } >"${TF_DIR}/backend.hcl"
    make -C k8s deps
    tf init -input=false -lockfile=readonly -backend-config=backend.hcl
    ;;
  plan)
    args=(-input=false -no-color -out=tfplan)
    [[ -n "${IMAGE_TAG:-}" ]] && args+=(-var "image_tag=${IMAGE_TAG}")
    # IMAGE_TAGS_JSON: per-image overrides, e.g. {"cdc-applier":"1.2.0"} (release tags)
    [[ -n "${IMAGE_TAGS_JSON:-}" ]] && args+=(-var "image_tags=${IMAGE_TAGS_JSON}")
    set +e
    tf plan "${args[@]}" -detailed-exitcode | tee plan.txt
    code=${PIPESTATUS[0]}
    set -e
    [[ ${code} -eq 1 ]] && exit 1
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      {
        echo "### terraform plan: aws-${TF_ENV}"
        echo '<details><summary>plan</summary>'
        echo
        echo '```'
        tail -c 60000 plan.txt
        echo '```'
        echo '</details>'
      } >>"${GITHUB_STEP_SUMMARY}"
    fi
    ;;
  apply)
    tf apply -input=false -auto-approve tfplan
    ;;
  *)
    echo "usage: $0 init|plan|apply" >&2
    exit 2
    ;;
esac
