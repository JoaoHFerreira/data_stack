# One IAM role for one or more Kubernetes service accounts (IRSA). The trust policy pins the
# exact subjects (no wildcards) and the STS audience.
resource "aws_iam_role" "this" {
  name                 = var.name
  description          = "IRSA: ${join(", ", [for sa in var.service_accounts : "${sa.namespace}/${sa.name}"])}"
  max_session_duration = var.max_session_duration
  permissions_boundary = var.permissions_boundary_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "ServiceAccountWebIdentity"
      Effect    = "Allow"
      Principal = { Federated = var.oidc_provider_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${var.oidc_issuer}:aud" = "sts.amazonaws.com"
          "${var.oidc_issuer}:sub" = [for sa in var.service_accounts : "system:serviceaccount:${sa.namespace}:${sa.name}"]
        }
      }
    }]
  })

  tags = var.tags
}

resource "aws_iam_role_policy" "this" {
  count = var.attach_policy && var.policy_json != null ? 1 : 0

  name   = var.name
  role   = aws_iam_role.this.id
  policy = var.policy_json
}

resource "aws_iam_role_policy_attachment" "this" {
  for_each = toset(var.managed_policy_arns)

  role       = aws_iam_role.this.name
  policy_arn = each.value
}
