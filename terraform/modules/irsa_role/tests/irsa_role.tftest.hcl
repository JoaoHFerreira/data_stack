mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  name              = "data-stack-dev-bronze-runner"
  oidc_provider_arn = "arn:aws:iam::123456789012:oidc-provider/oidc.eks.us-east-1.amazonaws.com/id/ABC123"
  oidc_issuer       = "oidc.eks.us-east-1.amazonaws.com/id/ABC123"
  service_accounts  = [{ namespace = "data-pipelines", name = "bronze-runner" }]
  policy_json       = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
  tags              = { Project = "data-stack" }
}

run "trust_policy_pins_subject_and_audience" {
  command = apply

  assert {
    condition     = jsondecode(aws_iam_role.this.assume_role_policy).Statement[0].Condition.StringEquals["oidc.eks.us-east-1.amazonaws.com/id/ABC123:sub"] == ["system:serviceaccount:data-pipelines:bronze-runner"]
    error_message = "sub must be exactly system:serviceaccount:<ns>:<sa>"
  }

  assert {
    condition     = jsondecode(aws_iam_role.this.assume_role_policy).Statement[0].Condition.StringEquals["oidc.eks.us-east-1.amazonaws.com/id/ABC123:aud"] == "sts.amazonaws.com"
    error_message = "aud must be sts.amazonaws.com"
  }

  assert {
    condition     = jsondecode(aws_iam_role.this.assume_role_policy).Statement[0].Principal.Federated == var.oidc_provider_arn && jsondecode(aws_iam_role.this.assume_role_policy).Statement[0].Action == "sts:AssumeRoleWithWebIdentity"
    error_message = "only web identity from the cluster OIDC provider may assume the role"
  }

  assert {
    condition     = length(regexall("StringLike", aws_iam_role.this.assume_role_policy)) == 0
    error_message = "the trust policy must not use wildcards (StringLike)"
  }

  assert {
    condition     = length(aws_iam_role_policy.this) == 1 && aws_iam_role.this.name == "data-stack-dev-bronze-runner"
    error_message = "the inline policy must be attached to the named role"
  }
}

run "several_service_accounts_and_no_inline_policy" {
  command = apply

  variables {
    service_accounts = [
      { namespace = "airflow", name = "airflow-scheduler" },
      { namespace = "airflow", name = "airflow-worker" },
    ]
    policy_json         = null
    managed_policy_arns = ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
  }

  assert {
    condition     = length(jsondecode(aws_iam_role.this.assume_role_policy).Statement[0].Condition.StringEquals["oidc.eks.us-east-1.amazonaws.com/id/ABC123:sub"]) == 2
    error_message = "every service account must be a trusted subject"
  }

  assert {
    condition     = length(aws_iam_role_policy.this) == 0 && length(aws_iam_role_policy_attachment.this) == 1
    error_message = "no inline policy, one managed policy expected"
  }
}

run "rejects_wildcard_service_account" {
  command = plan

  variables {
    service_accounts = [{ namespace = "data-pipelines", name = "*" }]
  }

  expect_failures = [var.service_accounts]
}

run "rejects_issuer_with_scheme" {
  command = plan

  variables {
    oidc_issuer = "https://oidc.eks.us-east-1.amazonaws.com/id/ABC123"
  }

  expect_failures = [var.oidc_issuer]
}
