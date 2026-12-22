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

variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.40.0.0/16"
}

variable "az_count" {
  description = "Availability zones."
  type        = number
  default     = 3
}

variable "single_nat_gateway" {
  description = "One NAT gateway (dev) or one per AZ (prod)."
  type        = bool
  default     = true
}

variable "kubernetes_version" {
  description = "EKS version."
  type        = string
  default     = "1.34"
}

variable "node_groups" {
  description = "EKS managed node groups (null: the eks module defaults, system + spot batch)."
  type        = any
  default     = null
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs allowed on the public EKS endpoint ([] = private only)."
  type        = list(string)
  default     = []
}

variable "cluster_admin_arns" {
  description = "IAM principals (people, break-glass roles) with cluster-admin access."
  type        = list(string)
  default     = []
}

variable "grant_ci_cluster_access" {
  description = "Give the GitHub Actions roles of envs/bootstrap cluster access (apply: cluster admin, plan: admin view)."
  type        = bool
  default     = true
}

variable "db_instances" {
  description = "RDS instances (null: databases module defaults commerce/operations/platform)."
  type        = any
  default     = null
}

variable "db_multi_az" {
  description = "Multi-AZ for every RDS instance."
  type        = bool
  default     = false
}

variable "db_instance_class" {
  description = "Instance class for the OLTP sources (null: module default)."
  type        = string
  default     = null
}

variable "deletion_protection" {
  description = "Deletion protection for EKS and RDS, and no force-destroy of buckets/repositories (prod)."
  type        = bool
  default     = false
}

variable "kafka_mode" {
  description = "strimzi | msk_serverless | msk_provisioned."
  type        = string
  default     = "strimzi"
}

variable "image_tag" {
  description = "Tag of our images deployed by the charts (null: the tag in each chart's values-aws.yaml)."
  type        = string
  default     = null
}

variable "enable_platform" {
  description = "Install the k8s charts and Secrets. false for the first apply (cluster first), see README."
  type        = bool
  default     = true
}

variable "releases" {
  description = "Releases to install (platform module)."
  type        = any
  default     = {}
}

variable "release_overrides" {
  description = "Extra values per release (platform module)."
  type        = any
  default     = {}
}

variable "charts_dir" {
  description = "k8s charts directory (null: <repo>/k8s/charts)."
  type        = string
  default     = null
}

variable "image_tags" {
  description = "Per-image tag overrides, e.g. { cdc-applier = \"1.2.0\" } (release tags <component>/vX.Y.Z). Falls back to image_tag."
  type        = map(string)
  default     = {}
}
