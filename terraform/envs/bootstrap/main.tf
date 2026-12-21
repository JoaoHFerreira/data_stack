# Once per AWS account, with administrator credentials: the Terraform state bucket and the
# GitHub Actions OIDC roles CI uses for everything afterwards.

module "state" {
  source = "../../modules/state_backend"

  project     = var.project
  environment = "shared"
}

# The OIDC provider is per account: the first environment creates it, the others reuse it.
locals {
  envs  = sort(keys(var.environments))
  first = local.envs[0]
}

module "github_oidc_first" {
  source = "../../modules/github_oidc"

  project              = var.project
  environment          = local.first
  github_repository    = var.github_repository
  github_environment   = var.environments[local.first].github_environment
  create_oidc_provider = var.create_github_oidc_provider
  oidc_provider_arn    = var.create_github_oidc_provider ? null : "arn:aws:iam::${data.aws_caller_identity.current.account_id}:oidc-provider/token.actions.githubusercontent.com"
  state_bucket_arn     = module.state.bucket_arn
  state_kms_key_arn    = module.state.kms_key_arn
}

module "github_oidc" {
  source   = "../../modules/github_oidc"
  for_each = toset(slice(local.envs, 1, length(local.envs)))

  project              = var.project
  environment          = each.value
  github_repository    = var.github_repository
  github_environment   = var.environments[each.value].github_environment
  create_oidc_provider = false
  oidc_provider_arn    = module.github_oidc_first.oidc_provider_arn
  state_bucket_arn     = module.state.bucket_arn
  state_kms_key_arn    = module.state.kms_key_arn
}

data "aws_caller_identity" "current" {}
