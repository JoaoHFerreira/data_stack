data "aws_region" "current" {}

locals {
  prefix = "${var.project}-${var.environment}"

  tags = merge(var.tags, {
    Project     = var.project
    Environment = var.environment
    Component   = "iam-workloads"
    ManagedBy   = "terraform"
  })

  # Policy per workload, built with jsonencode so it is known at plan time (and testable).
  policies = { for key, w in var.workloads : key => jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [for st in [
        {
          Sid      = "ListOwnPrefixes"
          Effect   = "Allow"
          Action   = "s3:ListBucket"
          Resource = var.lake_bucket_arn
          Condition = {
            StringLike = {
              "s3:prefix" = flatten([for p in distinct(concat(w.read, w.write, w.write_no_delete)) : [p, "${p}/", "${p}/*"]])
            }
          }
        },
        {
          Sid      = "BucketLocation"
          Effect   = "Allow"
          Action   = ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
          Resource = var.lake_bucket_arn
        },
        {
          Sid      = "ReadObjects"
          Effect   = "Allow"
          Action   = ["s3:GetObject", "s3:GetObjectVersion"]
          Resource = [for p in distinct(concat(w.read, w.write, w.write_no_delete)) : "${var.lake_bucket_arn}/${p}/*"]
        },
        {
          Sid      = "KmsDecrypt"
          Effect   = "Allow"
          Action   = ["kms:Decrypt", "kms:DescribeKey"]
          Resource = var.lake_kms_key_arn
          Condition = {
            StringEquals = { "kms:ViaService" = "s3.${data.aws_region.current.region}.amazonaws.com" }
          }
        },
      ] : st if length(concat(w.read, w.write, w.write_no_delete)) > 0],
      [for st in [{
        Sid      = "WriteObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
        Resource = [for p in w.write : "${var.lake_bucket_arn}/${p}/*"]
      }] : st if length(w.write) > 0],
      [for st in [{
        Sid      = "AppendObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
        Resource = [for p in w.write_no_delete : "${var.lake_bucket_arn}/${p}/*"]
      }] : st if length(w.write_no_delete) > 0],
      [for st in [{
        Sid      = "KmsEncrypt"
        Effect   = "Allow"
        Action   = ["kms:GenerateDataKey"]
        Resource = var.lake_kms_key_arn
        Condition = {
          StringEquals = { "kms:ViaService" = "s3.${data.aws_region.current.region}.amazonaws.com" }
        }
      }] : st if length(concat(w.write, w.write_no_delete)) > 0],
      flatten([for j in w.extra_policy_json == null ? [] : [w.extra_policy_json] : jsondecode(j).Statement]),
    )
  }) }
}

module "role" {
  source   = "../irsa_role"
  for_each = var.workloads

  name              = "${local.prefix}-${each.key}"
  oidc_provider_arn = var.oidc_provider_arn
  oidc_issuer       = var.oidc_issuer
  service_accounts = [for sa in coalesce(each.value.service_accounts, [each.key]) : {
    namespace = each.value.namespace
    name      = sa
  }]
  policy_json              = local.policies[each.key]
  attach_policy            = length(concat(each.value.read, each.value.write, each.value.write_no_delete)) > 0 || each.value.extra_policy_json != null
  permissions_boundary_arn = var.permissions_boundary_arn

  tags = merge(local.tags, { Name = "${local.prefix}-${each.key}", ServiceAccountNamespace = each.value.namespace })
}
