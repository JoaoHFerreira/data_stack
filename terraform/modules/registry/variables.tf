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

variable "images" {
  description = "Image names (docs/component-contract.md, RUNTIME_CONTRACT.md §8); one ECR repository <project>-<env>/<image> each."
  type        = list(string)
  default = [
    "duckdb-bronze", "duckdb-silver", "duckdb-gold", "spark-bronze", "spark-silver", "rust-bronze",
    "rust-silver", "quality-checks", "cdc-applier", "cdc-connect", "cdc-connect-strimzi", "oltp-simulator",
  ]

  validation {
    condition     = alltrue([for i in var.images : can(regex("^[a-z0-9]+([._-][a-z0-9]+)*$", i))])
    error_message = "image names must be lowercase ECR repository names."
  }
}

variable "keep_tagged_images" {
  description = "Tagged images kept per repository (older ones expire)."
  type        = number
  default     = 50
}

variable "untagged_expiry_days" {
  description = "Days before untagged images (e.g. replaced build cache layers) expire."
  type        = number
  default     = 7
}

variable "force_delete" {
  description = "Delete repositories that still contain images on destroy (dev only)."
  type        = bool
  default     = false
}

variable "pull_principal_arns" {
  description = "Extra principals (e.g. another account's node role) allowed to pull. Same-account roles use IAM instead."
  type        = list(string)
  default     = []
}
