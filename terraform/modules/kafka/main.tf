data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  prefix      = "${var.project}-${var.environment}"
  name        = "${local.prefix}-kafka"
  msk         = var.mode != "strimzi"
  serverless  = var.mode == "msk_serverless"
  provisioned = var.mode == "msk_provisioned"

  tags = merge(var.tags, {
    Project     = var.project
    Environment = var.environment
    Component   = "kafka"
    ManagedBy   = "terraform"
  })

  cluster_arn = local.serverless ? one(aws_msk_serverless_cluster.this[*].arn) : one(aws_msk_cluster.this[*].arn)
  # kafka-cluster resource ARNs: topic/group ARNs replace "cluster" with "topic"/"group".
  arn_base = "arn:${data.aws_partition.current.partition}:kafka:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}"
}

resource "aws_security_group" "msk" {
  count = local.msk ? 1 : 0

  name        = local.name
  description = "Kafka (IAM auth, TLS 9098) from the EKS cluster"
  vpc_id      = var.vpc_id
  tags        = merge(local.tags, { Name = local.name })
}

resource "aws_vpc_security_group_ingress_rule" "msk" {
  for_each = local.msk ? { for i, sg in var.allowed_security_group_ids : tostring(i) => sg } : {}

  security_group_id            = aws_security_group.msk[0].id
  description                  = "Kafka IAM/TLS from allowed security group ${each.key}"
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 9098
  to_port                      = 9098
}

resource "aws_msk_serverless_cluster" "this" {
  count = local.serverless ? 1 : 0

  cluster_name = local.name

  vpc_config {
    subnet_ids         = var.subnet_ids
    security_group_ids = [aws_security_group.msk[0].id]
  }

  client_authentication {
    sasl {
      iam {
        enabled = true
      }
    }
  }

  tags = local.tags
}

resource "aws_kms_key" "msk" {
  count = local.provisioned ? 1 : 0

  description             = "${local.name} at-rest encryption"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  tags                    = local.tags
}

resource "aws_cloudwatch_log_group" "msk" {
  count = local.provisioned ? 1 : 0

  name              = "/aws/msk/${local.name}"
  retention_in_days = 30
  tags              = local.tags
}

resource "aws_msk_cluster" "this" {
  count = local.provisioned ? 1 : 0

  cluster_name           = local.name
  kafka_version          = var.kafka_version
  number_of_broker_nodes = length(var.subnet_ids)

  broker_node_group_info {
    instance_type   = var.broker_instance_type
    client_subnets  = var.subnet_ids
    security_groups = [aws_security_group.msk[0].id]
    storage_info {
      ebs_storage_info {
        volume_size = var.broker_volume_gb
      }
    }
  }

  client_authentication {
    unauthenticated = false
    sasl {
      iam = true
    }
  }

  encryption_info {
    encryption_at_rest_kms_key_arn = aws_kms_key.msk[0].arn
    encryption_in_transit {
      client_broker = "TLS"
      in_cluster    = true
    }
  }

  logging_info {
    broker_logs {
      cloudwatch_logs {
        enabled   = true
        log_group = aws_cloudwatch_log_group.msk[0].name
      }
    }
  }

  tags = local.tags
}

locals {
  cluster_parts = local.msk ? split("/", local.cluster_arn) : []
  # Policy for the cdc-connect / cdc-applier service accounts with MSK IAM auth.
  client_policy_json = local.msk ? jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Cluster"
        Effect   = "Allow"
        Action   = ["kafka-cluster:Connect", "kafka-cluster:DescribeCluster"]
        Resource = local.cluster_arn
      },
      {
        Sid    = "CdcTopicsAndGroups"
        Effect = "Allow"
        Action = [
          "kafka-cluster:CreateTopic", "kafka-cluster:DescribeTopic", "kafka-cluster:ReadData",
          "kafka-cluster:WriteData", "kafka-cluster:AlterTopic", "kafka-cluster:DescribeTopicDynamicConfiguration",
          "kafka-cluster:AlterGroup", "kafka-cluster:DescribeGroup",
        ]
        Resource = [
          "${local.arn_base}:topic/${local.cluster_parts[1]}/${local.cluster_parts[2]}/cdc.*",
          "${local.arn_base}:topic/${local.cluster_parts[1]}/${local.cluster_parts[2]}/_cdc*",
          "${local.arn_base}:group/${local.cluster_parts[1]}/${local.cluster_parts[2]}/cdc-*",
        ]
      },
    ]
  }) : null
}
