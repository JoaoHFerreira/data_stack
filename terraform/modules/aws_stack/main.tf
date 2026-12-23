data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  prefix       = "${var.project}-${var.environment}"
  cluster_name = "${local.prefix}-eks"
  account      = data.aws_caller_identity.current.account_id
  p            = data.aws_partition.current.partition

  ci_access = var.grant_ci_cluster_access ? {
    gha-terraform-apply = { principal_arn = "arn:${local.p}:iam::${local.account}:role/${local.prefix}-gha-terraform-apply", policy = "AmazonEKSClusterAdminPolicy" }
    gha-terraform-plan  = { principal_arn = "arn:${local.p}:iam::${local.account}:role/${local.prefix}-gha-terraform-plan", policy = "AmazonEKSAdminViewPolicy" }
  } : {}
  admin_access = { for i, arn in var.cluster_admin_arns : "admin-${i}" => { principal_arn = arn, policy = "AmazonEKSClusterAdminPolicy" } }

  db_defaults = {
    commerce   = { engine = "postgres", database = "commerce" }
    operations = { engine = "mysql", database = "operations" }
    platform   = { engine = "postgres", database = "airflow", cdc = false, instance_class = "db.t4g.small" }
  }
  db_instances = { for k, v in coalesce(var.db_instances, local.db_defaults) : k => merge(v,
    { multi_az = var.db_multi_az },
    var.db_instance_class != null && k != "platform" ? { instance_class = var.db_instance_class } : {},
  ) }
}

module "network" {
  source = "../network"

  project            = var.project
  environment        = var.environment
  tags               = var.tags
  vpc_cidr           = var.vpc_cidr
  az_count           = var.az_count
  single_nat_gateway = var.single_nat_gateway
  cluster_name       = local.cluster_name
}

module "eks" {
  source = "../eks"

  project                      = var.project
  environment                  = var.environment
  tags                         = var.tags
  kubernetes_version           = var.kubernetes_version
  subnet_ids                   = module.network.private_subnet_ids
  endpoint_public_access_cidrs = var.endpoint_public_access_cidrs
  node_groups                  = var.node_groups == null ? null : var.node_groups
  access_entries               = merge(local.ci_access, local.admin_access)
  deletion_protection          = var.deletion_protection
}

module "lake" {
  source = "../lake"

  project       = var.project
  environment   = var.environment
  tags          = var.tags
  force_destroy = !var.deletion_protection
}

module "registry" {
  source = "../registry"

  project      = var.project
  environment  = var.environment
  tags         = var.tags
  force_delete = !var.deletion_protection
}

module "kafka" {
  source = "../kafka"

  project                    = var.project
  environment                = var.environment
  tags                       = var.tags
  mode                       = var.kafka_mode
  vpc_id                     = module.network.vpc_id
  subnet_ids                 = module.network.private_subnet_ids
  allowed_security_group_ids = [module.eks.cluster_security_group_id]
}

module "iam_workloads" {
  source = "../iam_workloads"

  project           = var.project
  environment       = var.environment
  tags              = var.tags
  oidc_provider_arn = module.eks.oidc_provider_arn
  oidc_issuer       = module.eks.oidc_issuer
  lake_bucket_arn   = module.lake.bucket_arn
  lake_kms_key_arn  = module.lake.kms_key_arn
  lake_prefixes     = module.lake.prefixes

  # With MSK (IAM auth), Kafka clients need kafka-cluster permissions too.
  workloads = merge(
    {
      bronze-runner  = { namespace = "data-pipelines", write = ["raw", "bronze"], write_no_delete = ["_runs/bronze"] }
      silver-runner  = { namespace = "data-pipelines", read = ["bronze", "_runs/bronze"], write = ["silver", "quarantine", "quality"], write_no_delete = ["_runs/silver"] }
      gold-runner    = { namespace = "data-pipelines", read = ["silver"], write = ["gold"], write_no_delete = ["quality/gold"] }
      cdc-applier    = { namespace = "cdc", write = ["silver", "_cdc", "bronze/cdc"], extra_policy_json = module.kafka.client_policy_json }
      metabase       = { namespace = "bi", read = ["gold"] }
      oltp-simulator = { namespace = "sources" }
      airflow = {
        namespace        = "airflow"
        service_accounts = ["airflow-scheduler", "airflow-worker", "airflow-triggerer", "airflow-webserver", "airflow-api-server", "airflow-dag-processor"]
        write_no_delete  = ["airflow-logs"]
      }
    },
    var.kafka_mode == "strimzi" ? {} : { cdc-connect = { namespace = "cdc", extra_policy_json = module.kafka.client_policy_json } },
  )
}

module "databases" {
  source = "../databases"

  project                    = var.project
  environment                = var.environment
  tags                       = var.tags
  vpc_id                     = module.network.vpc_id
  subnet_ids                 = module.network.database_subnet_ids
  allowed_security_group_ids = [module.eks.cluster_security_group_id]
  instances                  = local.db_instances
  deletion_protection        = var.deletion_protection
}

module "secrets" {
  source = "../secrets"

  project              = var.project
  environment          = var.environment
  tags                 = var.tags
  recovery_window_days = var.deletion_protection ? 30 : 0
}

module "platform" {
  source = "../platform"
  count  = var.enable_platform ? 1 : 0

  environment    = var.environment
  target         = "aws"
  charts_dir     = var.charts_dir
  image_registry = module.registry.image_registry
  image_tag      = var.image_tag
  image_tags     = var.image_tags
  lake           = { bucket = module.lake.bucket_name, region = data.aws_region.current.region }
  role_arns      = module.iam_workloads.role_arns
  databases = {
    commerce_host   = module.databases.endpoints["commerce"]
    operations_host = module.databases.endpoints["operations"]
  }
  kafka             = var.kafka_mode == "strimzi" ? null : { bootstrap_servers = module.kafka.bootstrap_servers }
  releases          = merge(var.releases, { minio = false })
  release_overrides = var.release_overrides
  secrets_ready     = module.k8s_secrets[0].ready

  depends_on = [module.eks]
}

module "k8s_secrets" {
  source = "../k8s_secrets"
  count  = var.enable_platform ? 1 : 0

  # Generated secrets only (placeholders have no value yet).
  secret_arns            = { for k, v in module.secrets.secret_arns : k => v if contains(concat(module.secrets.db_secret_names, module.secrets.generated_secret_names), k) }
  rds_master_secret_arns = module.databases.master_secret_arns
  platform_db = contains(keys(local.db_instances), "platform") ? {
    instance = "platform"
    host     = module.databases.endpoints["platform"]
    port     = module.databases.ports["platform"]
  } : null
  namespaces_ready = module.platform[0].runtime_id

  depends_on = [module.eks]
}
