data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  prefix  = "${var.project}-${var.environment}"
  account = data.aws_caller_identity.current.account_id
  p       = data.aws_partition.current.partition
  region  = data.aws_region.current.region
  issuer  = "token.actions.githubusercontent.com"
  repo    = var.github_repository
  gh_env  = coalesce(var.github_environment, var.environment)

  provider_arn = var.create_oidc_provider ? aws_iam_openid_connect_provider.github[0].arn : var.oidc_provider_arn

  tags = merge(var.tags, {
    Project     = var.project
    Environment = var.environment
    Component   = "github-oidc"
    ManagedBy   = "terraform"
  })

  role_names = {
    plan     = "${local.prefix}-gha-terraform-plan"
    apply    = "${local.prefix}-gha-terraform-apply"
    ecr_push = "${local.prefix}-gha-ecr-push"
  }

  trust = {
    plan = {
      StringEquals = {
        "${local.issuer}:aud" = "sts.amazonaws.com"
        "${local.issuer}:sub" = concat(["repo:${local.repo}:pull_request"], [for r in var.plan_refs : "repo:${local.repo}:ref:${r}"])
      }
    }
    apply = {
      StringEquals = {
        "${local.issuer}:aud" = "sts.amazonaws.com"
        "${local.issuer}:sub" = "repo:${local.repo}:environment:${local.gh_env}"
      }
    }
    ecr_push = {
      StringEquals = { "${local.issuer}:aud" = "sts.amazonaws.com" }
      StringLike   = { "${local.issuer}:sub" = [for r in var.push_refs : "repo:${local.repo}:ref:${r}"] }
    }
  }

  # Terraform state: this environment's keys only (envs/<dir>/terraform.tfstate layout:
  # key = "<env>/terraform.tfstate").
  state_statements = [
    {
      Sid       = "StateList"
      Effect    = "Allow"
      Action    = "s3:ListBucket"
      Resource  = var.state_bucket_arn
      Condition = { StringLike = { "s3:prefix" = ["${var.environment}/*"] } }
    },
    {
      Sid      = "StateRead"
      Effect   = "Allow"
      Action   = ["s3:GetObject"]
      Resource = "${var.state_bucket_arn}/${var.environment}/*"
    },
    {
      Sid      = "StateLock"
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:DeleteObject"]
      Resource = "${var.state_bucket_arn}/${var.environment}/*.tflock"
    },
    {
      Sid      = "StateKms"
      Effect   = "Allow"
      Action   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
      Resource = var.state_kms_key_arn
    },
  ]

  # Plan evaluates ephemeral secret reads (platform module): this env's secrets + RDS-managed ones.
  secret_read = {
    Sid      = "ReadStackSecrets"
    Effect   = "Allow"
    Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    Resource = ["arn:${local.p}:secretsmanager:${local.region}:${local.account}:secret:${var.project}/${var.environment}/*", "arn:${local.p}:secretsmanager:${local.region}:${local.account}:secret:rds!db-*"]
  }

  policies = {
    plan = jsonencode({
      Version   = "2012-10-17"
      Statement = concat(local.state_statements, [local.secret_read, { Sid = "KmsDecryptSecrets", Effect = "Allow", Action = "kms:Decrypt", Resource = "*", Condition = { StringEquals = { "kms:ViaService" = "secretsmanager.${local.region}.amazonaws.com" } } }])
    })

    apply = jsonencode({
      Version = "2012-10-17"
      Statement = concat(
        [for s in local.state_statements : s if s.Sid != "StateLock"],
        [
          {
            Sid      = "StateWrite"
            Effect   = "Allow"
            Action   = ["s3:PutObject", "s3:DeleteObject"]
            Resource = "${var.state_bucket_arn}/${var.environment}/*"
          },
          {
            Sid    = "StackServices"
            Effect = "Allow"
            Action = [
              "ec2:*", "eks:*", "s3:*", "ecr:*", "rds:*", "kms:*", "secretsmanager:*", "logs:*",
              "kafka:*", "kafka-cluster:*", "elasticloadbalancing:*", "autoscaling:*", "cloudwatch:*",
              "sts:GetCallerIdentity", "iam:Get*", "iam:List*",
            ]
            Resource = "*"
          },
          {
            Sid    = "IamOnlyForStackRoles"
            Effect = "Allow"
            Action = ["iam:*"]
            Resource = [
              "arn:${local.p}:iam::${local.account}:role/${local.prefix}-*",
              "arn:${local.p}:iam::${local.account}:policy/${local.prefix}-*",
              "arn:${local.p}:iam::${local.account}:instance-profile/${local.prefix}-*",
              "arn:${local.p}:iam::${local.account}:oidc-provider/oidc.eks.${local.region}.amazonaws.com/*",
            ]
          },
          {
            Sid      = "ServiceLinkedRoles"
            Effect   = "Allow"
            Action   = "iam:CreateServiceLinkedRole"
            Resource = "*"
          },
          {
            # The CI roles are managed by envs/bootstrap only: no self-escalation.
            Sid      = "NoChangesToCiRoles"
            Effect   = "Deny"
            Action   = ["iam:*"]
            Resource = "arn:${local.p}:iam::${local.account}:role/${var.project}-*-gha-*"
          },
        ],
      )
    })

    ecr_push = jsonencode({
      Version = "2012-10-17"
      Statement = [
        { Sid = "Login", Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
        {
          Sid    = "PushStackRepositories"
          Effect = "Allow"
          Action = [
            "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer",
            "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
            "ecr:DescribeImages", "ecr:DescribeRepositories",
          ]
          Resource = "arn:${local.p}:ecr:${local.region}:${local.account}:repository/${local.prefix}/*"
        },
        {
          Sid       = "RepositoryKms"
          Effect    = "Allow"
          Action    = ["kms:Decrypt", "kms:GenerateDataKey"]
          Resource  = "*"
          Condition = { StringEquals = { "kms:ViaService" = "ecr.${local.region}.amazonaws.com" } }
        },
      ]
    })
  }
}

resource "aws_iam_openid_connect_provider" "github" {
  count = var.create_oidc_provider ? 1 : 0

  url            = "https://${local.issuer}"
  client_id_list = ["sts.amazonaws.com"]
  tags           = merge(local.tags, { Name = "github-actions" })
}

resource "aws_iam_role" "this" {
  for_each = local.role_names

  name                 = each.value
  description          = "GitHub Actions (${local.repo}): ${each.key}"
  max_session_duration = 3600
  permissions_boundary = each.key == "apply" ? var.apply_permissions_boundary_arn : null

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = local.provider_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = local.trust[each.key]
    }]
  })

  tags = merge(local.tags, { Name = each.value })
}

resource "aws_iam_role_policy" "this" {
  for_each = local.role_names

  name   = each.value
  role   = aws_iam_role.this[each.key].id
  policy = local.policies[each.key]
}

# Plan sees everything read-only (ReadOnlyAccess excludes secret values and object data).
resource "aws_iam_role_policy_attachment" "plan_readonly" {
  role       = aws_iam_role.this["plan"].name
  policy_arn = "arn:${local.p}:iam::aws:policy/ReadOnlyAccess"
}
