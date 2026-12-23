# Terraform: the data stack's infrastructure

Every resource of the stack as code, for **AWS** (S3 lake, EKS, ECR, RDS, optional MSK, IAM)
and a **local** environment with the same shape (kind + MinIO), so developers run the real
charts locally. Kubernetes workloads come from the Helm charts in [`../k8s/charts`](../k8s/charts),
installed by Terraform with the values Terraform computes (role ARNs, bucket, registry, DB
hosts). The interface between both is [`../k8s/RUNTIME_CONTRACT.md`](../k8s/RUNTIME_CONTRACT.md).

Contents: [Architecture](#architecture) · [Layout](#layout) · [Environments](#environments-and-promotion)
· [Bootstrap](#bootstrap-once-per-aws-account) · [Plan / apply](#plan-and-apply) · [Local](#local-environment)
· [CI roles](#github-actions-roles-for-cicd) · [Modules](#modules) · [Security](#security-model)
· [Testing](#testing) · [Versions](#versions-and-lock-files) · [Cost](#cost-notes)
· [Teardown](#destroy--teardown) · [Troubleshooting](#troubleshooting) · [Assumptions](#assumptions-and-open-points)

## Architecture

### AWS

```mermaid
flowchart TB
  subgraph acct["AWS account"]
    subgraph vpc["VPC 10.40.0.0/16 (network)"]
      subgraph pub["public subnets ×AZ"]
        NAT["NAT gateway(s)"]
        LB[load balancers]
      end
      subgraph priv["private subnets ×AZ"]
        subgraph eks["EKS data-stack-&lt;env&gt;-eks (eks)"]
          SYS[node group system<br/>on-demand]
          BAT[node group batch<br/>SPOT, taint pool=batch]
          PODS["pods: airflow · data-pipelines · cdc · sources · bi<br/>(platform: helm_release of k8s/charts)"]
        end
        EP[VPC endpoints<br/>ECR api/dkr, STS]
        MSK[(MSK optional<br/>kafka)]
      end
      subgraph dbs["database subnets ×AZ (no internet route)"]
        PG[(RDS PostgreSQL 16<br/>commerce, logical replication)]
        MY[(RDS MySQL 8.0<br/>operations, binlog ROW/GTID)]
        PL[(RDS PostgreSQL<br/>platform: Airflow/Metabase DBs)]
      end
      S3EP[S3 gateway endpoint]
    end
    S3[(S3 data-stack-&lt;env&gt;-lake-*<br/>raw · bronze · silver · gold · quarantine · quality · _cdc · _runs · airflow-logs<br/>SSE-KMS, TLS-only, versioned)]
    LOGS[(S3 access logs)]
    ECR[(ECR data-stack-&lt;env&gt;/&lt;image&gt;<br/>immutable, scan on push)]
    SM[Secrets Manager<br/>db-* · airflow · RDS masters]
    IAM[IAM: IRSA role per service account<br/>GitHub OIDC CI roles]
    KMS[KMS keys: lake, eks, rds, ecr, secrets, state]
  end
  GH[GitHub Actions] -- OIDC --> IAM
  PODS -- IRSA --> S3
  PODS --> PG & MY & PL
  PODS -. MSK mode .-> MSK
  SYS & BAT -- pull --> EP --> ECR
  PODS --> S3EP --> S3
  S3 --> LOGS
  SM -- ephemeral read → k8s Secrets --> PODS
```

### Local

```mermaid
flowchart LR
  TF[terraform apply<br/>envs/local] --> KIND[kind cluster data-stack<br/>local_cluster]
  TF --> PR[platform target=local]
  subgraph KIND
    RT[pipeline-runtime: namespaces, SAs,<br/>lake-config, lake-s3-credentials]
    MINIO[(MinIO bucket lake<br/>ns lake)]
    OLTP[(Postgres commerce + MySQL operations<br/>ns sources)]
    MORE[kafka · cdc-applier · airflow · trino · metabase · observability<br/>opt-in]
  end
  PR --> RT --> MINIO
  PR --> OLTP
  PR -.-> MORE
```

Same charts, same names (namespaces, service accounts, Secrets, ConfigMaps, DNS names);
only the values differ (`values-local.yaml` vs `values-aws.yaml` + computed values).

## Layout

```
terraform/
├── README.md · AGENTS.md · Makefile · .tflint.hcl · .gitignore
├── scripts/
│   ├── versions.env          # tool + provider versions (single source of truth)
│   ├── install-tools.sh      # pinned terraform/tflint(+aws)/trivy/kind into .bin (checksums)
│   ├── mirror-providers.sh   # SANDBOX/OFFLINE ONLY: filesystem provider mirror
│   ├── lock-providers.sh     # every lock file, 3 platforms
│   └── gen-docs.py           # module README inputs/outputs tables
├── tests/mocks/aws/          # shared mock data for terraform test
├── modules/                  # one concern each (README.md + AGENTS.md + tests/ in each)
│   ├── network  eks  lake  registry  irsa_role  iam_workloads  databases  kafka
│   ├── secrets  k8s_secrets  platform  github_oidc  state_backend  local_cluster
│   └── aws_stack             # composition used by aws-dev and aws-prod
└── envs/
    ├── bootstrap/            # once per account: state bucket + GitHub OIDC CI roles
    ├── local/                # kind + MinIO + charts (local state)
    ├── aws-dev/              # S3 backend, terraform.tfvars (cheap)
    └── aws-prod/             # same code as aws-dev, different tfvars (HA, protected)
```

## Environments and promotion

| | local | aws-dev | aws-prod |
|---|---|---|---|
| Cluster | kind (1 node) | EKS, 2 AZ, t3.large + spot batch | EKS, 3 AZ, m7i.xlarge ×3 + spot batch |
| Lake | MinIO bucket `lake` | S3 `data-stack-dev-lake-<sfx>` | S3 `data-stack-prod-lake-<sfx>` |
| Databases | StatefulSets | RDS single-AZ | RDS Multi-AZ, deletion protection, final snapshots |
| NAT | — | 1 | 1 per AZ |
| Kafka | Strimzi | Strimzi | Strimzi (or `kafka_mode = msk_*`) |
| State | local file | S3 `dev/terraform.tfstate` | S3 `prod/terraform.tfstate` |
| API endpoint | localhost | public, `0.0.0.0/0` (IAM-authenticated) | private (runner in VPC or listed CIDRs) |

```mermaid
flowchart LR
  PR[pull request] -->|make lint test-unit<br/>plan dev with -plan role| REV[review]
  REV -->|merge to main| DEV[apply aws-dev<br/>GitHub Environment aws-dev]
  DEV -->|images pushed to dev ECR,<br/>tag v*| PROMO[copy images by digest<br/>to prod ECR]
  PROMO --> PROD[apply aws-prod<br/>Environment aws-prod: required reviewers]
```

What each directory is for and what to check before an apply: [envs/README.md](envs/README.md).

Prod differs from dev only by `terraform.tfvars` and `backend.hcl` (`make validate` fails if
the code of the two directories diverges).

## Bootstrap (once per AWS account)

```bash
cd terraform/envs/bootstrap
cp terraform.tfvars.example terraform.tfvars      # github_repository = "<owner>/<repo>"
terraform init && terraform apply                  # admin credentials, local state
terraform output                                   # state_bucket, state_kms_key_arn, ci_role_arns
# move the bootstrap state into its bucket:
cp backend.hcl.example backend.hcl                 # fill bucket + kms_key_id
# uncomment `backend "s3" {}` in versions.tf, then
terraform init -migrate-state -backend-config=backend.hcl
```

The state backend uses **native S3 locking** (`use_lockfile = true`): no DynamoDB table.

## Plan and apply

```bash
cd terraform/envs/aws-dev
cp backend.hcl.example backend.hcl                 # bucket/kms from bootstrap outputs
terraform init -backend-config=backend.hcl
make -C ../../../k8s deps                          # chart dependencies (airflow, kafka, common)

# first apply only: the cluster must exist before the helm/kubernetes providers connect
terraform apply -var enable_platform=false
terraform apply                                    # charts + Secrets
aws eks update-kubeconfig --name "$(terraform output -raw cluster_name)"
```

After the first apply, run once against the MySQL source (binlog retention cannot be set by a
parameter group): `CALL mysql.rds_set_configuration('binlog retention hours', 24);` and
create the Metabase database on the platform instance: `CREATE DATABASE metabase;`.

aws-prod: same commands in `envs/aws-prod`. Its endpoint is private: run from a runner inside
the VPC, or set `endpoint_public_access_cidrs` to the runners' egress CIDRs.

## Local environment

```bash
make -C k8s deps                                   # once
make -C cdc image-strimzi image-applier            # only for the releases kafka and cdc_applier
cd terraform/envs/local && terraform init
terraform apply -target=module.cluster             # the cluster first: the seed Job needs our image in it
make -C ../../../oltp_simulator image && kind load docker-image oltp-simulator:dev --name data-stack
terraform apply                                    # runtime + MinIO + OLTP sources
kind load docker-image cdc-connect-strimzi:dev cdc-applier:dev --name data-stack
terraform apply -var 'releases={kafka=true,cdc_applier=true,airflow=true,trino=true,metabase=true,observability=true}'
terraform destroy
```

Or `make -C terraform test-integration` (apply + destroy; `KEEP=1` keeps it). It installs the
databases without seed and workload, which need the `oltp-simulator` image inside the cluster.

## GitHub Actions roles (for CI/CD)

Created by `envs/bootstrap` per environment (`<project>` = `data-stack`):

| Role name | Trusted `sub` | Permissions |
|-----------|---------------|-------------|
| `data-stack-<env>-gha-terraform-plan` | `repo:<owner>/<repo>:pull_request`, `repo:<owner>/<repo>:ref:refs/heads/main` | `ReadOnlyAccess`, state read + `*.tflock` write under `<env>/`, read `data-stack/<env>/*` and RDS secrets (plan opens ephemeral reads), EKS `AmazonEKSAdminViewPolicy` |
| `data-stack-<env>-gha-terraform-apply` | `repo:<owner>/<repo>:environment:aws-<env>` (GitHub Environment) | stack services, IAM only on `data-stack-<env>-*`, state write under `<env>/`, EKS cluster admin; explicit deny on `data-stack-*-gha-*` |
| `data-stack-<env>-gha-ecr-push` | `repo:<owner>/<repo>:ref:refs/heads/main`, `…:ref:refs/tags/v*`, `…:ref:refs/tags/*/v*` (component release tags) | push/pull `data-stack-<env>/*` in ECR |

All pin `aud = sts.amazonaws.com`. Workflow usage:

```yaml
permissions: {id-token: write, contents: read}
steps:
  - uses: aws-actions/configure-aws-credentials@v4
    with:
      role-to-assume: arn:aws:iam::${{ vars.AWS_ACCOUNT_ID }}:role/data-stack-dev-gha-terraform-plan
      aws-region: us-east-1
  - run: terraform -chdir=terraform/envs/aws-dev init -backend-config=backend.hcl && terraform -chdir=terraform/envs/aws-dev plan -lock=false
```

`make image IMAGE_REGISTRY=$(terraform output -raw image_registry)` gives the ECR reference
(`<account>.dkr.ecr.<region>.amazonaws.com/data-stack-<env>/<image>:<tag>`).

## Modules

| Module | Concern | Key outputs |
|--------|---------|-------------|
| [network](modules/network) | VPC, 3 subnet tiers, NAT, S3/ECR/STS endpoints, flow logs | `vpc_id`, `private_subnet_ids`, `database_subnet_ids` |
| [eks](modules/eks) | cluster, node groups (spot batch), OIDC, add-ons, access entries | `cluster_endpoint`, `oidc_provider_arn`, `oidc_issuer` |
| [lake](modules/lake) | S3 lake (one bucket, prefixes), KMS, policies, lifecycle, access logs | `bucket_name`, `uris`, `kms_key_arn` |
| [registry](modules/registry) | ECR per image | `image_registry`, `repository_urls` |
| [irsa_role](modules/irsa_role) | one IRSA role | `arn` |
| [iam_workloads](modules/iam_workloads) | IRSA roles per runtime SA, per-prefix S3 | `role_arns` |
| [databases](modules/databases) | RDS Postgres 16 / MySQL 8.0 / platform, CDC parameter groups | `endpoints`, `master_secret_arns` |
| [kafka](modules/kafka) | strimzi \| msk_serverless \| msk_provisioned | `bootstrap_servers`, `client_policy_json` |
| [secrets](modules/secrets) | Secrets Manager entries, write-only generated values | `secret_arns` |
| [k8s_secrets](modules/k8s_secrets) | Secrets Manager → Kubernetes Secrets (ephemeral, `data_wo`) | `secrets`, `ready` |
| [platform](modules/platform) | helm releases of k8s/charts + computed values | `releases`, `computed_values` |
| [github_oidc](modules/github_oidc) | GitHub OIDC + plan/apply/push roles | `role_arns`, `role_names` |
| [state_backend](modules/state_backend) | state bucket + KMS | `bucket`, `kms_key_arn` |
| [local_cluster](modules/local_cluster) | kind cluster | `endpoint`, client certs |
| [aws_stack](modules/aws_stack) | composition for aws-dev / aws-prod | everything above |

Each module README has the full inputs/outputs tables (generated by `make docs`).

## Security model

- **Workload identity**: one IAM role per Kubernetes service account (IRSA), trust pinned to
  `system:serviceaccount:<ns>:<sa>` and `aud=sts.amazonaws.com`; S3 rights per lake prefix
  (bronze-runner → raw/bronze, appends _runs/bronze; silver-runner → reads bronze and _runs/bronze, writes silver/quarantine/quality, appends _runs/silver;
  gold-runner → reads silver, writes gold, appends quality/gold;
  cdc-applier → silver, _cdc, bronze/cdc; airflow → append airflow-logs). No static AWS keys in
  the cloud. Node role has no CNI or S3 rights; IMDSv2 hop limit 1 keeps pods off it.
- **Encryption**: KMS CMKs with rotation for the lake, EKS Secrets, RDS (storage, master
  secrets, PI), ECR, Secrets Manager and the state. Bucket policy denies non-TLS, TLS < 1.2
  and other KMS keys.
- **Network**: nodes, endpoints and MSK in private subnets; RDS in subnets without internet
  route, reachable only from the cluster security group; default SG without rules.
- **Secrets**: RDS master passwords managed by RDS; generated passwords written through
  write-only attributes from ephemeral values; Kubernetes Secrets written with `data_wo`.
  No secret value is in plan or state.
- **CI**: GitHub OIDC (no AWS keys in GitHub); apply only from a protected GitHub Environment;
  plan read-only; apply cannot modify CI roles.
- **Scanner exceptions** are inline `#trivy:ignore:<id>` with the reason next to the resource.

## Testing

| Command | What | Needs |
|---------|------|-------|
| `make lint` | `fmt -check`, docs tables up to date, `init -lockfile=readonly` + `validate` of every module and env, aws-dev/aws-prod code identical, tflint (terraform `all` preset + aws ruleset), trivy config (HIGH/CRITICAL) | tools, providers |
| `make test-unit` | `terraform test` in every module and env with **mock providers** (no credentials, no network, no Docker) | tools, providers |
| `make test-integration` | real apply + destroy of envs/local | Docker, ~4 GB RAM, `make -C k8s deps` |
| `make image` / `make clean` | nothing to do / remove `.terraform` and local state | |

What the unit tests assert: SSE-KMS + rotation, public access block, TLS-only and KMS-key
policies, lifecycle per prefix, access logging; IAM policies scoped to the right prefixes and
actions (no `*`); IRSA trust `sub`/`aud`; GitHub OIDC trust (repo + ref / environment) and
role names; ECR immutability, scan on push, lifecycle; RDS parameter groups (logical
replication, binlog ROW/FULL/GTID), managed passwords, privacy; EKS encryption, access mode,
IMDSv2, spot batch pool; MSK IAM/TLS; secrets never in state; chart install order, values and
namespaces; naming and tags; variable validations.

CI (GitHub Actions) runs `make -C terraform tools lint test-unit` (registry.terraform.io is
reachable there; no mirror needed) and `terraform plan` per env with the plan role.

## Versions and lock files

Terraform **1.17.3** (`required_version >= 1.11` for ephemeral resources and write-only
attributes; modules `>= 1.9`). Providers: hashicorp/aws 6.75.0, helm 3.3.0, kubernetes 3.6.0,
random 3.9.1, tehcyx/kind 0.13.0. Modules use ranges (`>= 6.0, < 7.0`), envs pessimistic
constraints (`~> 6.75`); every root (modules and envs, since `terraform test` inits them)
commits a `.terraform.lock.hcl` with `h1:` hashes for **linux_amd64, linux_arm64,
darwin_arm64** (`make lock`). On a machine with registry access, `make lock` also adds `zh:`
hashes; other platforms: add them to `LOCK_PLATFORMS` in `scripts/versions.env`.

Offline / sandbox (registry.terraform.io unreachable):

```bash
scripts/mirror-providers.sh /path/to/mirror     # zips from releases.hashicorp.com + GitHub, checksum-verified
export TF_CLI_CONFIG_FILE=/path/to/mirror/terraformrc
make lock FS_MIRROR=/path/to/mirror
```

The committed configuration never references the mirror.

## Cost notes

- dev: EKS control plane (~$73/month), 1 NAT gateway (~$33 + data), 3 interface endpoints × 2 AZ (~$45), 3 small RDS
  instances, 2 t3.large nodes. The spot group `batch` has 0 nodes, and stays so: no autoscaler is installed and no pod
  tolerates its taint ([modules/eks](modules/eks/AGENTS.md#gotchas)).
- prod: 3 NAT gateways, Multi-AZ RDS (×2), larger nodes. MSK provisioned is the most expensive
  Kafka option; Strimzi in the cluster is the default.
- S3: Bucket Keys cut KMS requests; raw/bronze move to IA (30 d) and Glacier IR; quarantine and
  logs expire; noncurrent versions expire after 30 days.

## Destroy / teardown

```bash
terraform -chdir=envs/local destroy
terraform -chdir=envs/aws-dev destroy             # dev: buckets/repos force-destroyed
```

prod: set `deletion_protection = false` in tfvars and apply first (EKS, RDS, buckets keep
data otherwise), RDS final snapshots remain. The bootstrap state bucket has
`prevent_destroy`; remove it deliberately.

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `Kubernetes cluster unreachable` on first apply | apply with `-var enable_platform=false` first |
| helm: `found in Chart.yaml, but missing in charts/` | `make -C k8s deps` |
| oltp release never ready | it is installed without wait; check its hook Jobs; image loaded? (`kind load`) |
| `doesn't match any of the checksums previously recorded` | lock file lacks your platform: `make lock` |
| `Invalid for_each argument` | keys must be known at plan time: key by name/index, never by IDs |
| kind: `kubeadm init ... wait-control-plane` | the host cannot run nested kubelets (seen in CI sandboxes); use a normal Docker host |
| CI plan: AccessDenied on `*.tflock` | backend key must be `<env>/terraform.tfstate` |

## Assumptions and open points

- Lake: one bucket per env, named `<prefix>-lake-<suffix>` (the suffix makes the name globally
  unique). The charts take the name from values.
- The cdc-applier writes its changelog under `bronze/cdc/` (from the chart's job specs), so
  its role writes there too; silver processors write `quarantine/` and `quality/`, the gold processor `quality/gold/`.
- RDS master users are `postgres` / `root`; the `db-bootstrap` Job creates the app users with
  the passwords Terraform generated.
- MSK mode needs IAM auth support in the Connect/applier images (not in cdc/ yet).
- The `metabase` database and MySQL binlog retention are one-time SQL steps (above).
- EKS 1.34 and kindest/node v1.34.0 are the defaults; adjust `kubernetes_version` as EKS moves.
