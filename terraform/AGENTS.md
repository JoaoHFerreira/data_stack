# AGENTS.md — terraform/

Instructions for AI coding agents. Human docs: [README.md](README.md).

## Purpose

All infrastructure of the data stack as Terraform: AWS (VPC, EKS, S3 lake, ECR, RDS, optional
MSK, IAM/IRSA, Secrets Manager, GitHub OIDC CI roles, state backend) and a local environment of
the same shape (kind + MinIO). Kubernetes workloads are the Helm charts of `../k8s/charts`,
installed by the `platform` module. The names shared with the charts and pipelines are fixed
by [`../k8s/RUNTIME_CONTRACT.md`](../k8s/RUNTIME_CONTRACT.md).
Before editing `envs/`, read [envs/AGENTS.md](envs/AGENTS.md).

Each module has its own `AGENTS.md`: [aws_stack](modules/aws_stack/AGENTS.md), [network](modules/network/AGENTS.md),
[eks](modules/eks/AGENTS.md), [lake](modules/lake/AGENTS.md), [registry](modules/registry/AGENTS.md),
[irsa_role](modules/irsa_role/AGENTS.md), [iam_workloads](modules/iam_workloads/AGENTS.md),
[databases](modules/databases/AGENTS.md), [kafka](modules/kafka/AGENTS.md), [secrets](modules/secrets/AGENTS.md),
[k8s_secrets](modules/k8s_secrets/AGENTS.md), [platform](modules/platform/AGENTS.md),
[github_oidc](modules/github_oidc/AGENTS.md), [state_backend](modules/state_backend/AGENTS.md),
[local_cluster](modules/local_cluster/AGENTS.md). Their human docs are listed in [docs/README.md](../docs/README.md).

## File tree

```
terraform/
├── AGENTS.md / README.md        # this file / human reference
├── Makefile                     # lint, test-unit, test-integration, image, clean (+ tools, lock, docs, fmt)
├── .tflint.hcl                  # terraform preset "all" + aws ruleset 0.50.0
├── .gitignore                   # .terraform/, state, backend.hcl, .bin/
├── scripts/versions.env         # tool + provider versions (edit here first)
├── scripts/install-tools.sh     # pinned tools into .bin (checksums verified)
├── scripts/mirror-providers.sh  # SANDBOX/OFFLINE ONLY: filesystem mirror + terraformrc
├── scripts/lock-providers.sh    # regenerate every .terraform.lock.hcl for 3 platforms
├── scripts/gen-docs.py          # module README Inputs/Outputs tables (make docs / docs-check)
├── tests/mocks/aws/aws.tfmock.hcl  # shared mock data (account 123456789012, us-east-1, valid ARNs)
├── modules/<name>/              # versions.tf, variables.tf, main.tf, outputs.tf, tests/, README.md, AGENTS.md
│   ├── network                  # VPC, subnets, NAT, endpoints, flow logs
│   ├── eks                      # cluster, node groups, OIDC, add-ons (+IRSA), access entries
│   ├── lake                     # S3 lake bucket + access logs bucket + KMS
│   ├── registry                 # ECR repo per image
│   ├── irsa_role                # generic IRSA role (used by eks, iam_workloads)
│   ├── iam_workloads            # IRSA roles per runtime SA (contract §2)
│   ├── databases                # RDS commerce (pg16), operations (mysql8.0), platform (pg)
│   ├── kafka                    # strimzi | msk_serverless | msk_provisioned switch
│   ├── secrets                  # Secrets Manager entries, write-only generated values
│   ├── k8s_secrets              # SM/RDS secrets → k8s Secrets (ephemeral + data_wo)
│   ├── platform                 # helm_release of k8s/charts + computed values
│   ├── github_oidc              # GitHub OIDC provider + plan/apply/ecr-push roles
│   ├── state_backend            # state bucket + KMS
│   ├── local_cluster            # kind cluster
│   └── aws_stack                # composition for aws-dev/aws-prod
└── envs/
    ├── bootstrap/               # per account: state_backend + github_oidc per env
    ├── local/                   # local_cluster + platform(target=local), local state
    ├── aws-dev/                 # aws_stack; versions/providers/variables/main/outputs + tfvars
    └── aws-prod/                # IDENTICAL .tf files to aws-dev; own tfvars/backend
```

## Commands

```bash
make -C terraform tools            # pinned tools into terraform/.bin
make -C terraform lint             # fmt-check, docs-check, validate (lockfile=readonly), tflint, trivy
make -C terraform test-unit        # terraform test everywhere, mocked providers
make -C terraform test-integration # local apply + destroy (Docker, kind)
make -C terraform lock             # after changing a provider version or constraint
make -C terraform docs             # after changing variables/outputs
make -C terraform fmt              # formats every file
cd terraform/modules/lake && terraform init -backend=false && terraform test   # one module

# Offline sandbox (registry.terraform.io unreachable):
terraform/scripts/mirror-providers.sh /tmp/.../providers
export TF_CLI_CONFIG_FILE=/tmp/.../providers/terraformrc TOOLS_DIR=/tmp/.../tools
make -C terraform lock FS_MIRROR=/tmp/.../providers
```

`make -C terraform test-integration KEEP=1` leaves the kind cluster for you to look at; `LOCAL_VARS` replaces the
`-var` arguments of that apply. After a change of variables or outputs, add or change an assertion in the `tests/` of
the module too.

## Conventions

- Naming `<project>-<env>-<component>`; project defaults to `data-stack` (contract
  `name_prefix` = `data-stack-<env>`). IRSA roles `<prefix>-<service account>`, ECR
  `<prefix>/<image>`, secrets `<project>/<env>/<k8s secret name>`, CI roles `<prefix>-gha-*`.
- Every module merges `Project`, `Environment`, `Component`, `ManagedBy` tags over `var.tags`;
  envs add provider `default_tags`.
- `project`/`environment` validated in every module; validate every input that has a
  domain (CIDRs, versions, enums, day counts).
- Versions: Terraform >= 1.9 in modules (>= 1.11 where ephemeral/write-only is used); module
  provider ranges (`>= 6.0, < 7.0`), env pins (`~> 6.75`), lock files committed for every
  root (modules too: `terraform test` initializes them).
- Policies are `jsonencode()` with ARNs computed from names (not `aws_iam_policy_document`,
  not read-back ARNs): known at plan time and assertable with mocks.
- `for_each`/`count` keys must be known at plan time: names or indices, never IDs/ARNs.
- Scanner exceptions: inline `#trivy:ignore:AVD-AWS-XXXX <reason>` right above the resource.

## Invariants — do not break

1. Contract names (namespaces, service accounts, Secret names and namespaces, ConfigMap keys,
   release names, image names) come from `../k8s/RUNTIME_CONTRACT.md`; change them there and in
   the charts in the same change.
2. Least privilege per layer (iam_workloads tests): bronze-runner writes raw/bronze only;
   silver-runner reads bronze and _runs/bronze (for the task check_columns), writes silver/quarantine/quality;
   both append run records to _runs/<layer>; gold-runner reads silver, writes gold and appends quality/gold
   (the results of its rules, not those of silver); cdc-applier writes silver/_cdc/bronze/cdc;
   airflow appends airflow-logs; no `Resource "*"` or `s3:*` in workload policies.
3. No secret values in state: RDS `manage_master_user_password`, `secret_string_wo` from
   `ephemeral "random_password"`, `kubernetes_secret_v1.data_wo` from ephemeral reads.
4. aws-dev and aws-prod have identical `.tf` files (checked by `make validate`).
5. The platform module only uses the helm provider; AWS-only logic stays in k8s_secrets.
6. The provider mirror is a sandbox aid: nothing committed may reference it.
7. Do not edit outside `terraform/`, except for the contract and the charts in the case of invariant 1.

## How to

- **Add a module**: `modules/<m>/{versions,variables,main,outputs}.tf`, `tests/<m>.tftest.hcl`
  (`mock_provider "aws" { source = "../../tests/mocks/aws" }`), `README.md` with the
  `BEGIN_TF_DOCS` markers, `AGENTS.md`; `make docs lock lint test-unit`.
- **Add a resource**: tags, naming, encryption; an assertion for its security property.
- **Add a runtime role**: an entry in `aws_stack` `workloads` (and the iam_workloads default)
  + the SA in the contract/chart + a test.
- **Add an image**: `registry` `images` default (+ ECR push role covers `<prefix>/*`); if a chart runs it, also
  `tags` in `platform`, or it keeps the placeholder tag. `make -C ci test-unit` checks both lists.
- **Add an env**: copy `envs/aws-dev` (all `.tf` files), new tfvars + backend key `<env>/...`,
  add the env to bootstrap `environments` (CI roles), extend the `validate` diff in the Makefile.
- **Bump a provider**: `scripts/versions.env` + constraints, `make lock` (and the mirror offline).

## Gotchas

- `release_overrides` is `any` and is not read with `lookup(map, key, {})`: values differ in shape per release, and
  Terraform rejects a default of another type. Keys are the release names (`oltp`, not `oltp_simulator`).
- Local images are never pulled: a release that needs one waits until the Helm timeout (15 min) if it was not
  loaded with `kind load`. `make test-integration` therefore turns off the OLTP seed and workload (`LOCAL_VARS`).
- `terraform test` cannot mock or override **ephemeral resources** (their values are random):
  k8s_secrets has `strict_json` (default true) which tests set to false; aws_stack/env tests
  run with `enable_platform = false`.
- Mocked computed attributes are random strings: providers validate ARNs, so ARN defaults are
  in `tests/mocks/aws/aws.tfmock.hcl`; assert on inputs or computed names, use `try()` for
  nested optional blocks.
- Conditional expressions need one type: build optional policy statements with
  `[for st in [...] : st if cond]`, not `cond ? [] : [...]`.
- First AWS apply: `-var enable_platform=false` (providers need the cluster).
- MySQL binlog retention and the `metabase` database are SQL steps, not Terraform.
- kind inside some sandboxes fails at `kubeadm wait-control-plane` (nested kubelet): that is
  the host, not the module.
- `trivy` must run with `--skip-version-check --skip-check-update` offline.
