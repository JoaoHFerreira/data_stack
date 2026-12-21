variable "project" {
  description = "Project name, first part of every resource name (<project>-<env>-<component>)."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,18}[a-z0-9]$", var.project))
    error_message = "project must be 3-20 characters: lowercase letters, digits and dashes, starting with a letter."
  }
}

variable "environment" {
  description = "Environment name (local, dev, prod, ...)."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{1,9}$", var.environment))
    error_message = "environment must be 2-10 lowercase letters or digits, starting with a letter."
  }
}

variable "tags" {
  description = "Extra tags for every resource (merged over the module's standard tags)."
  type        = map(string)
  default     = {}
}

variable "github_repository" {
  description = "GitHub repository allowed to assume the roles, as <owner>/<repo>."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "github_repository must be <owner>/<repo>."
  }
}

variable "create_oidc_provider" {
  description = "Create the account's token.actions.githubusercontent.com provider (once per account). false: pass oidc_provider_arn."
  type        = bool
  default     = true
}

variable "oidc_provider_arn" {
  description = "Existing GitHub OIDC provider ARN when create_oidc_provider = false."
  type        = string
  default     = null

  validation {
    condition     = var.create_oidc_provider || var.oidc_provider_arn != null
    error_message = "oidc_provider_arn is required when create_oidc_provider is false."
  }
}

variable "github_environment" {
  description = "GitHub Environment that gates terraform apply (protection rules / required reviewers). Default: the environment name."
  type        = string
  default     = null
}

variable "plan_refs" {
  description = "Git refs (besides pull requests) allowed to run terraform plan."
  type        = list(string)
  default     = ["refs/heads/main"]
}

variable "push_refs" {
  description = "Git ref patterns allowed to push images (StringLike)."
  type        = list(string)
  default     = ["refs/heads/main", "refs/tags/v*", "refs/tags/*/v*"]
}

variable "state_bucket_arn" {
  description = "ARN of the Terraform state bucket (state_backend module)."
  type        = string
}

variable "state_kms_key_arn" {
  description = "ARN of the state bucket's KMS key."
  type        = string
}

variable "apply_permissions_boundary_arn" {
  description = "Optional permissions boundary for the apply role."
  type        = string
  default     = null
}
