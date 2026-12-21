# Secrets are read ephemerally and written through data_wo: their values never enter the
# Terraform plan or state.

locals {
  copies = merge([for name, _ in var.secret_arns : {
    for ns in lookup(var.namespaces, name, [var.default_namespace]) : "${ns}/${name}" => { name = name, namespace = ns }
  }]...)
  admins = { for inst, name in var.admin_secrets : "sources/${name}" => { name = name, instance = inst } if contains(keys(var.rds_master_secret_arns), inst) }
}

ephemeral "aws_secretsmanager_secret_version" "app" {
  for_each  = var.secret_arns
  secret_id = each.value
}

ephemeral "aws_secretsmanager_secret_version" "master" {
  for_each  = var.rds_master_secret_arns
  secret_id = each.value
}

resource "kubernetes_secret_v1" "app" {
  for_each = local.copies

  metadata {
    name        = each.value.name
    namespace   = each.value.namespace
    labels      = var.labels
    annotations = { "data-stack.io/source" = var.secret_arns[each.value.name], "data-stack.io/ready-after" = sha1(var.namespaces_ready) }
  }

  data_wo          = try(jsondecode(ephemeral.aws_secretsmanager_secret_version.app[each.value.name].secret_string), {})
  data_wo_revision = var.revision

  lifecycle {
    precondition {
      condition     = !var.strict_json || can(jsondecode(ephemeral.aws_secretsmanager_secret_version.app[each.value.name].secret_string))
      error_message = "Secrets Manager value of ${each.value.name} must be a JSON object."
    }
  }
}

resource "kubernetes_secret_v1" "admin" {
  for_each = local.admins

  metadata {
    name        = each.value.name
    namespace   = "sources"
    labels      = var.labels
    annotations = { "data-stack.io/source" = var.rds_master_secret_arns[each.value.instance], "data-stack.io/ready-after" = sha1(var.namespaces_ready) }
  }

  data_wo          = try(jsondecode(ephemeral.aws_secretsmanager_secret_version.master[each.value.instance].secret_string), {})
  data_wo_revision = var.revision

  lifecycle {
    precondition {
      condition     = !var.strict_json || can(jsondecode(ephemeral.aws_secretsmanager_secret_version.master[each.value.instance].secret_string))
      error_message = "RDS master secret of ${each.value.instance} must be a JSON object."
    }
  }
}

locals {
  platform_creds = var.platform_db == null ? null : try(
    jsondecode(ephemeral.aws_secretsmanager_secret_version.master[var.platform_db.instance].secret_string),
    { username = "invalid", password = "invalid" }, # only reachable with strict_json = false (tests)
  )
}

resource "kubernetes_secret_v1" "airflow_metadata" {
  count = var.platform_db == null ? 0 : 1

  metadata {
    name      = "airflow-metadata"
    namespace = "airflow"
    labels    = var.labels
  }

  data_wo = {
    connection = format("postgresql://%s:%s@%s:%d/airflow?sslmode=require",
    urlencode(local.platform_creds.username), urlencode(local.platform_creds.password), var.platform_db.host, var.platform_db.port)
  }
  data_wo_revision = var.revision

  depends_on = [kubernetes_secret_v1.app]
}

resource "kubernetes_secret_v1" "metabase_appdb" {
  count = var.platform_db == null ? 0 : 1

  metadata {
    name      = "metabase-appdb"
    namespace = "bi"
    labels    = var.labels
  }

  data_wo = {
    host     = var.platform_db.host
    port     = tostring(var.platform_db.port)
    dbname   = var.metabase_database
    user     = local.platform_creds.username
    password = local.platform_creds.password
  }
  data_wo_revision = var.revision

  depends_on = [kubernetes_secret_v1.app]
}
