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

variable "bucket_suffix" {
  description = "Suffix for global uniqueness; null = 8 hex chars derived from account and region."
  type        = string
  default     = null
}

variable "noncurrent_version_days" {
  description = "Days old state versions are kept (recovery)."
  type        = number
  default     = 90
}
