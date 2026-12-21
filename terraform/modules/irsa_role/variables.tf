variable "name" {
  description = "IAM role name. Convention: <project>-<env>-<service account> (k8s/RUNTIME_CONTRACT.md §2)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9+=,.@_-]{1,64}$", var.name))
    error_message = "name must be a valid IAM role name of at most 64 characters."
  }
}

variable "oidc_provider_arn" {
  description = "ARN of the cluster's IAM OIDC provider (eks module output oidc_provider_arn)."
  type        = string
}

variable "oidc_issuer" {
  description = "OIDC issuer host and path without https:// (eks module output oidc_issuer)."
  type        = string

  validation {
    condition     = !startswith(var.oidc_issuer, "https://")
    error_message = "oidc_issuer must not include the https:// scheme."
  }
}

variable "service_accounts" {
  description = "Kubernetes service accounts allowed to assume the role (trust condition sub = system:serviceaccount:<namespace>:<name>)."
  type = list(object({
    namespace = string
    name      = string
  }))

  validation {
    condition     = length(var.service_accounts) > 0
    error_message = "at least one service account is required."
  }

  validation {
    condition = alltrue([for sa in var.service_accounts :
    can(regex("^[a-z0-9]([-a-z0-9]*[a-z0-9])?$", sa.namespace)) && can(regex("^[a-z0-9]([-.a-z0-9]*[a-z0-9])?$", sa.name))])
    error_message = "namespaces and service account names must be valid Kubernetes names (no wildcards)."
  }
}

variable "policy_json" {
  description = "Inline policy document (JSON) attached to the role. null: no inline policy."
  type        = string
  default     = null
}

variable "managed_policy_arns" {
  description = "Managed policies attached to the role (e.g. AWS-managed policies of EKS add-ons)."
  type        = list(string)
  default     = []
}

variable "permissions_boundary_arn" {
  description = "Optional permissions boundary for the role."
  type        = string
  default     = null
}

variable "max_session_duration" {
  description = "Maximum session duration in seconds."
  type        = number
  default     = 3600
}

variable "tags" {
  description = "Tags for the role."
  type        = map(string)
  default     = {}
}

variable "attach_policy" {
  description = "Attach policy_json (must be known at plan time, unlike the policy itself)."
  type        = bool
  default     = true
}
