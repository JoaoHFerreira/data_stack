locals {
  prefix = "${var.project}-${var.environment}"
  path   = "${var.project}/${var.environment}"

  tags = merge(var.tags, {
    Project     = var.project
    Environment = var.environment
    Component   = "secrets"
    ManagedBy   = "terraform"
  })

  db_secrets = merge([for src, users in var.db_users : {
    for u in users : "db-${src}-${replace(u, "_", "-")}" => { username = u }
  }]...)
}

resource "aws_kms_key" "secrets" {
  description             = "${local.prefix} application secrets"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  tags                    = merge(local.tags, { Name = "${local.prefix}-secrets" })
}

resource "aws_kms_alias" "secrets" {
  name          = "alias/${local.prefix}-secrets"
  target_key_id = aws_kms_key.secrets.key_id
}

resource "aws_secretsmanager_secret" "this" {
  for_each = toset(concat(keys(local.db_secrets), keys(var.generated), var.placeholders))

  name                    = "${local.path}/${each.value}"
  description             = "${each.value} (mirrored into the Kubernetes Secret of the same name)"
  kms_key_id              = aws_kms_key.secrets.arn
  recovery_window_in_days = var.recovery_window_days
  tags                    = merge(local.tags, { Name = each.value, KubernetesSecret = each.value })
}

# Values are generated ephemerally and written through write-only attributes: they are never
# stored in the Terraform plan or state.
ephemeral "random_password" "db" {
  for_each = local.db_secrets

  length           = 32
  special          = true
  override_special = "-_.~" # safe in URLs and connection strings
}

resource "aws_secretsmanager_secret_version" "db" {
  for_each = local.db_secrets

  secret_id = aws_secretsmanager_secret.this[each.key].id
  secret_string_wo = jsonencode({
    username = each.value.username
    password = ephemeral.random_password.db[each.key].result
  })
  secret_string_wo_version = var.rotation
}

ephemeral "random_password" "generated" {
  for_each = var.generated

  length  = 48
  special = false
}

resource "aws_secretsmanager_secret_version" "generated" {
  for_each = var.generated

  secret_id                = aws_secretsmanager_secret.this[each.key].id
  secret_string_wo         = jsonencode({ (each.value) = ephemeral.random_password.generated[each.key].result })
  secret_string_wo_version = var.rotation
}
