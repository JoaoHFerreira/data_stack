variable "project" {
  description = "Project name (k8s/RUNTIME_CONTRACT.md name_prefix = <project>-<env>)."
  type        = string
  default     = "data-stack"
}

variable "region" {
  description = "AWS region of the state bucket and the stacks."
  type        = string
  default     = "us-east-1"
}

variable "github_repository" {
  description = "GitHub repository (<owner>/<repo>) whose workflows may assume the CI roles."
  type        = string
}

variable "environments" {
  description = "Environments deployed from this AWS account; each gets its CI roles. GitHub Environment name per env (apply gate)."
  type        = map(object({ github_environment = optional(string) }))
  default = {
    dev  = { github_environment = "aws-dev" }
    prod = { github_environment = "aws-prod" }
  }
}

variable "create_github_oidc_provider" {
  description = "Create token.actions.githubusercontent.com in this account (false if it already exists)."
  type        = bool
  default     = true
}
