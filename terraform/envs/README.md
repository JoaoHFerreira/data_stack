# terraform/envs/: the environments

The directories you run Terraform in. Each one composes [modules](../modules) and keeps its own
state. Architecture, sizes, modules and troubleshooting are in [../README.md](../README.md);
this page is about choosing a directory and not breaking it.

| Directory | What it is for | State | A wrong `apply` or `destroy` costs |
|---|---|---|---|
| [`local`](local) | the stack on your machine: kind, MinIO, the Helm charts | file `terraform.tfstate` in the directory, not in Git | little: the local cluster and its data; make it again |
| [`bootstrap`](bootstrap) | once per AWS account: the state bucket and the GitHub Actions roles | a local file at first, then the bucket it created | CI can no longer log in to AWS, for example with a wrong `github_repository`. `destroy` is refused: the state bucket, which holds every environment's state, has `prevent_destroy` |
| [`aws-dev`](aws-dev) | the development account: cheap and disposable | S3, key `dev/terraform.tfstate` | **all dev data**: the lake and images are deleted with their contents, databases without a final snapshot or backups |
| [`aws-prod`](aws-prod) | production: same code as dev, protected settings | S3, key `prod/terraform.tfstate` | production down or changed. Deletion protection guards data only while it stays on |

`aws-dev` and `aws-prod` have identical `.tf` files (`make -C terraform validate` fails if not).
What differs is `terraform.tfvars` and `backend.hcl`. Everything AWS costs money from the first
apply: [cost notes](../README.md#cost-notes). Whether the AWS environments have ever been
applied is open point O1 in [CHECKLIST.md](../../docs/CHECKLIST.md#open-points).

## Who applies

- **AWS, normally CI.** A push to `main` deploys `aws-dev` without asking, then `aws-prod` after
  the approval set on its GitHub Environment, each only when its account ID is configured
  ([ci/README.md](../../ci/README.md)). Deploy or roll back by hand with the **Deploy** workflow.
  A change you apply from your machine is replaced by the next CI deploy unless it is merged.
- **By hand:** the first apply of an account ([bootstrap](../README.md#bootstrap-once-per-aws-account),
  then [plan and apply](../README.md#plan-and-apply)), and `local`
  ([local environment](../README.md#local-environment)).

## State

- AWS state is in one encrypted, versioned S3 bucket, locked with a lock file in the same bucket.
  Old versions are kept for a limited time (`noncurrent_version_days` in
  [state_backend](../modules/state_backend)).
- `backend.hcl` says which state you are changing. It is not in Git: copy
  `backend.hcl.example` and check the `key`. CI writes its own.
- `local` and a new `bootstrap` have only the file on your disk. If it is lost, Terraform no
  longer knows what it created. `make -C terraform clean` deletes the `local` state file but not
  the kind cluster; remove the cluster with `kind delete cluster --name data-stack`.

## Before an AWS apply

1. `aws sts get-caller-identity`: the account is the one of this directory.
2. `backend.hcl`: `key` starts with the environment of the directory (`dev/` or `prod/`).
3. Plan to a file and apply that file. Give the image tag that should run: without
   `-var image_tag=...` the charts go back to their default tag.

   ```bash
   terraform init -backend-config=backend.hcl
   terraform plan -var image_tag=TAG -out=change.tfplan
   terraform apply change.tfplan
   ```

4. Read the plan. Stop at any line that destroys or replaces the lake, a database, the cluster or
   a KMS key, unless that is the change you meant.
5. In `terraform.tfvars`, check the values inside `stack`. The plan refuses an unknown key
   (the keys are listed in [stack_keys.json](../modules/aws_stack/stack_keys.json)), but a key that
   is left out takes its default, and `deletion_protection` is off by default.
6. `-var enable_platform=false` is for the first apply only. On a running environment it plans
   to remove every Helm release and Kubernetes Secret.

Tearing down: [destroy / teardown](../README.md#destroy--teardown).
