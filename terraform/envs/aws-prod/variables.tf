variable "project" {
  description = "Project (name prefix <project>-<env>)."
  type        = string
  default     = "data-stack"
}

variable "environment" {
  description = "Environment name (dev, prod)."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "tags" {
  description = "Extra default tags."
  type        = map(string)
  default     = {}
}

variable "stack" {
  description = "Settings of modules/aws_stack (see its variables). The keys it takes are listed in modules/aws_stack/stack_keys.json; any other key is refused."
  type        = any
  default     = {}

  # An object type would not do this: Terraform drops the attributes it does not know.
  validation {
    condition     = length(setsubtract(keys(var.stack), local.stack_keys)) == 0
    error_message = "Unknown key in stack: ${join(", ", setsubtract(keys(var.stack), local.stack_keys))}. Known keys: ${join(", ", local.stack_keys)}."
  }
}

locals {
  stack_keys = jsondecode(file("${path.module}/../../modules/aws_stack/stack_keys.json"))
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs allowed on the public EKS endpoint ([] = private only)."
  type        = list(string)
  default     = []
}

variable "cluster_admin_arns" {
  description = "Principals with cluster-admin (people / break-glass)."
  type        = list(string)
  default     = []
}

variable "image_tag" {
  description = "Image tag deployed by the charts (CI passes the release tag)."
  type        = string
  default     = null
}

variable "enable_platform" {
  description = "Install charts and Secrets (false for the very first apply)."
  type        = bool
  default     = true
}

variable "image_tags" {
  description = "Per-image tag overrides (release tags <component>/vX.Y.Z). Falls back to image_tag."
  type        = map(string)
  default     = {}
}
