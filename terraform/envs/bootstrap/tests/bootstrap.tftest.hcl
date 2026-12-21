mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  github_repository = "acme/data_stack"
}

run "one_provider_roles_per_environment" {
  command = apply

  assert {
    condition     = output.ci_role_arns["dev"]["apply"] != "" && output.ci_role_arns["prod"]["ecr_push"] != ""
    error_message = "CI roles for dev and prod"
  }

  assert {
    condition     = module.github_oidc["prod"].oidc_provider_arn == module.github_oidc_first.oidc_provider_arn
    error_message = "prod reuses the provider created for dev"
  }
}
