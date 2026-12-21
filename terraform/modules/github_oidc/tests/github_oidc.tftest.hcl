mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project           = "data-stack"
  environment       = "dev"
  github_repository = "acme/data_stack"
  state_bucket_arn  = "arn:aws:s3:::data-stack-shared-tfstate-1a2b3c4d"
  state_kms_key_arn = "arn:aws:kms:us-east-1:123456789012:key/state"
}

run "role_names_for_ci" {
  command = apply

  assert {
    condition = output.role_names == {
      plan     = "data-stack-dev-gha-terraform-plan"
      apply    = "data-stack-dev-gha-terraform-apply"
      ecr_push = "data-stack-dev-gha-ecr-push"
    }
    error_message = "CI role names are part of the CI/CD contract"
  }

  assert {
    condition     = aws_iam_openid_connect_provider.github[0].url == "https://token.actions.githubusercontent.com" && aws_iam_openid_connect_provider.github[0].client_id_list == toset(["sts.amazonaws.com"])
    error_message = "GitHub OIDC provider with audience sts.amazonaws.com"
  }
}

run "trust_is_scoped_to_repo_refs_and_environment" {
  command = apply

  assert {
    condition     = jsondecode(output.trust_policies["apply"]).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"] == "repo:acme/data_stack:environment:dev"
    error_message = "apply only from the GitHub Environment (protection rules)"
  }

  assert {
    condition     = toset(jsondecode(output.trust_policies["plan"]).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"]) == toset(["repo:acme/data_stack:pull_request", "repo:acme/data_stack:ref:refs/heads/main"])
    error_message = "plan from pull requests and main only"
  }

  assert {
    condition     = toset(jsondecode(output.trust_policies["ecr_push"]).Statement[0].Condition.StringLike["token.actions.githubusercontent.com:sub"]) == toset(["repo:acme/data_stack:ref:refs/heads/main", "repo:acme/data_stack:ref:refs/tags/v*", "repo:acme/data_stack:ref:refs/tags/*/v*"])
    error_message = "image push from main and v* tags only"
  }

  assert {
    condition     = alltrue([for t in values(output.trust_policies) : jsondecode(t).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"])
    error_message = "every role pins the audience"
  }

  assert {
    condition     = alltrue([for t in values(output.trust_policies) : length(regexall("repo:\\*|acme/\\*", t)) == 0])
    error_message = "no wildcard repositories"
  }
}

run "permissions_are_scoped" {
  command = apply

  assert {
    condition     = one([for s in jsondecode(output.policies["ecr_push"]).Statement : s.Resource if s.Sid == "PushStackRepositories"]) == "arn:aws:ecr:us-east-1:123456789012:repository/data-stack-dev/*"
    error_message = "image push limited to this environment's repositories"
  }

  assert {
    condition     = one([for s in jsondecode(output.policies["plan"]).Statement : s.Resource if s.Sid == "StateLock"]) == "arn:aws:s3:::data-stack-shared-tfstate-1a2b3c4d/dev/*.tflock"
    error_message = "plan may only write lock files of its own state"
  }

  assert {
    condition     = anytrue([for s in jsondecode(output.policies["apply"]).Statement : s.Effect == "Deny" && s.Resource == "arn:aws:iam::123456789012:role/data-stack-*-gha-*"])
    error_message = "apply must not modify the CI roles"
  }

  assert {
    condition     = alltrue([for r in one([for s in jsondecode(output.policies["apply"]).Statement : s.Resource if s.Sid == "IamOnlyForStackRoles"]) : startswith(r, "arn:aws:iam::123456789012:role/data-stack-dev-") || !startswith(r, "arn:aws:iam::123456789012:role/")])
    error_message = "apply manages only this environment's roles"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.plan_readonly.policy_arn == "arn:aws:iam::aws:policy/ReadOnlyAccess"
    error_message = "plan is read-only"
  }
}

run "existing_provider_and_custom_environment" {
  command = apply
  variables {
    create_oidc_provider = false
    oidc_provider_arn    = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com"
    github_environment   = "aws-dev"
  }

  assert {
    condition     = length(aws_iam_openid_connect_provider.github) == 0 && jsondecode(output.trust_policies["apply"]).Statement[0].Condition.StringEquals["token.actions.githubusercontent.com:sub"] == "repo:acme/data_stack:environment:aws-dev"
    error_message = "reuse the account's provider; custom GitHub Environment"
  }
}

run "rejects_bad_repository" {
  command = plan
  variables {
    github_repository = "data_stack"
  }
  expect_failures = [var.github_repository]
}
