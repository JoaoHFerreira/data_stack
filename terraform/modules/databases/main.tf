data "aws_partition" "current" {}

locals {
  prefix = "${var.project}-${var.environment}"

  tags = merge(var.tags, {
    Project     = var.project
    Environment = var.environment
    Component   = "databases"
    ManagedBy   = "terraform"
  })

  engines = {
    postgres = {
      port   = 5432
      family = "postgres${split(".", var.postgres_version)[0]}"
      logs   = ["postgresql", "upgrade"]
      # Everything Debezium's pgoutput plugin needs; TLS forced.
      cdc_params = {
        "rds.logical_replication" = { value = "1", apply = "pending-reboot" }
        "max_replication_slots"   = { value = "10", apply = "pending-reboot" }
        "max_wal_senders"         = { value = "10", apply = "pending-reboot" }
        "wal_sender_timeout"      = { value = "0", apply = "immediate" }
      }
      base_params = {
        "rds.force_ssl"              = { value = "1", apply = "immediate" }
        "log_min_duration_statement" = { value = "1000", apply = "immediate" }
      }
    }
    mysql = {
      port   = 3306
      family = "mysql${var.mysql_version}"
      logs   = ["error", "slowquery"]
      cdc_params = {
        "binlog_format"            = { value = "ROW", apply = "immediate" }
        "binlog_row_image"         = { value = "FULL", apply = "immediate" }
        "binlog_row_metadata"      = { value = "FULL", apply = "immediate" }
        "gtid-mode"                = { value = "ON", apply = "pending-reboot" }
        "enforce_gtid_consistency" = { value = "ON", apply = "pending-reboot" }
      }
      base_params = {
        "require_secure_transport" = { value = "ON", apply = "immediate" }
        "slow_query_log"           = { value = "1", apply = "immediate" }
      }
    }
  }

  params = { for k, i in var.instances : k => merge(
    local.engines[i.engine].base_params,
    i.cdc ? local.engines[i.engine].cdc_params : {}
  ) }
}

resource "aws_kms_key" "rds" {
  description             = "${local.prefix} RDS storage, master secrets and Performance Insights"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  tags                    = merge(local.tags, { Name = "${local.prefix}-rds" })
}

resource "aws_kms_alias" "rds" {
  name          = "alias/${local.prefix}-rds"
  target_key_id = aws_kms_key.rds.key_id
}

resource "aws_db_subnet_group" "this" {
  name       = "${local.prefix}-oltp"
  subnet_ids = var.subnet_ids
  tags       = local.tags
}

resource "aws_security_group" "db" {
  for_each = var.instances

  name        = "${local.prefix}-db-${each.key}"
  description = "${each.key} ${each.value.engine} from the EKS cluster"
  vpc_id      = var.vpc_id
  tags        = merge(local.tags, { Name = "${local.prefix}-db-${each.key}" })
}

resource "aws_vpc_security_group_ingress_rule" "db" {
  # Keyed by position: security group IDs are unknown until the cluster exists.
  for_each = { for pair in setproduct(keys(var.instances), range(length(var.allowed_security_group_ids))) : "${pair[0]}/${pair[1]}" => {
    instance = pair[0]
    sg       = var.allowed_security_group_ids[pair[1]]
  } }

  security_group_id            = aws_security_group.db[each.value.instance].id
  description                  = "${var.instances[each.value.instance].engine} from allowed security group ${each.key}"
  referenced_security_group_id = each.value.sg
  ip_protocol                  = "tcp"
  from_port                    = local.engines[var.instances[each.value.instance].engine].port
  to_port                      = local.engines[var.instances[each.value.instance].engine].port
}

resource "aws_db_parameter_group" "this" {
  for_each = var.instances

  name   = "${local.prefix}-${each.key}"
  family = local.engines[each.value.engine].family

  dynamic "parameter" {
    for_each = local.params[each.key]
    content {
      name         = parameter.key
      value        = parameter.value.value
      apply_method = parameter.value.apply
    }
  }

  tags = local.tags

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_iam_role" "monitoring" {
  count = var.monitoring_interval > 0 ? 1 : 0

  name = "${local.prefix}-rds-monitoring"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "monitoring.rds.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
  tags = local.tags
}

resource "aws_iam_role_policy_attachment" "monitoring" {
  count = var.monitoring_interval > 0 ? 1 : 0

  role       = aws_iam_role.monitoring[0].name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}

resource "aws_db_instance" "this" {
  for_each = var.instances

  identifier     = "${local.prefix}-${each.key}"
  engine         = each.value.engine
  engine_version = coalesce(each.value.engine_version, each.value.engine == "postgres" ? var.postgres_version : var.mysql_version)
  instance_class = each.value.instance_class
  db_name        = each.value.database
  port           = local.engines[each.value.engine].port
  username       = each.value.engine == "postgres" ? "postgres" : "root"

  # The master password lives only in Secrets Manager (rotated by RDS), never in state.
  manage_master_user_password   = true
  master_user_secret_kms_key_id = aws_kms_key.rds.arn

  allocated_storage     = each.value.allocated_storage
  max_allocated_storage = each.value.max_allocated_storage
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.rds.arn

  multi_az               = each.value.multi_az
  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [aws_security_group.db[each.key].id]
  publicly_accessible    = false
  parameter_group_name   = aws_db_parameter_group.this[each.key].name
  ca_cert_identifier     = "rds-ca-rsa2048-g1"

  iam_database_authentication_enabled = true
  backup_retention_period             = var.backup_retention_days
  copy_tags_to_snapshot               = true
  deletion_protection                 = var.deletion_protection
  skip_final_snapshot                 = !var.deletion_protection
  final_snapshot_identifier           = var.deletion_protection ? "${local.prefix}-${each.key}-final" : null
  delete_automated_backups            = !var.deletion_protection
  auto_minor_version_upgrade          = true
  apply_immediately                   = !var.deletion_protection

  enabled_cloudwatch_logs_exports = local.engines[each.value.engine].logs
  monitoring_interval             = var.monitoring_interval
  monitoring_role_arn             = var.monitoring_interval > 0 ? aws_iam_role.monitoring[0].arn : null
  performance_insights_enabled    = var.performance_insights
  performance_insights_kms_key_id = var.performance_insights ? aws_kms_key.rds.arn : null

  tags = merge(local.tags, { Name = "${local.prefix}-${each.key}", Source = each.key })
}
