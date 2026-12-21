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
  description = "Settings of modules/aws_stack (see its variables): vpc_cidr, node_groups, db_multi_az, deletion_protection, kafka_mode, ..."
  type        = any
  default     = {}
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
