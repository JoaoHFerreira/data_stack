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

variable "kubernetes_version" {
  description = "EKS Kubernetes version (minor)."
  type        = string
  default     = "1.34"

  validation {
    condition     = can(regex("^1\\.[0-9]{2}$", var.kubernetes_version))
    error_message = "kubernetes_version must look like 1.34."
  }
}

variable "vpc_id" {
  description = "VPC of the cluster (network module output)."
  type        = string
}

variable "subnet_ids" {
  description = "Private subnets for the control plane ENIs and the nodes."
  type        = list(string)

  validation {
    condition     = length(var.subnet_ids) >= 2
    error_message = "EKS needs subnets in at least two AZs."
  }
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs allowed to reach the public API endpoint. [] keeps the endpoint private only (then Terraform/CI must run inside the VPC)."
  type        = list(string)
  default     = []
}

variable "node_groups" {
  description = <<-EOT
    Managed node groups. capacity_type SPOT for the batch pool (processor pods tolerate the
    taint). Labels/taints are applied to the Kubernetes nodes.
  EOT
  type = map(object({
    instance_types = list(string)
    capacity_type  = optional(string, "ON_DEMAND")
    min_size       = optional(number, 1)
    max_size       = optional(number, 3)
    desired_size   = optional(number, 1)
    disk_size_gb   = optional(number, 50)
    labels         = optional(map(string), {})
    taints = optional(list(object({
      key    = string
      value  = optional(string)
      effect = string
    })), [])
  }))

  default = {
    system = {
      instance_types = ["m7i.large", "m6i.large"]
      min_size       = 2
      max_size       = 4
      desired_size   = 2
      labels         = { "data-stack.io/pool" = "system" }
    }
    batch = {
      instance_types = ["m7i.xlarge", "m6i.xlarge", "m7a.xlarge", "m6a.xlarge", "r7i.xlarge"]
      capacity_type  = "SPOT"
      min_size       = 0
      max_size       = 10
      desired_size   = 0
      labels         = { "data-stack.io/pool" = "batch" }
      taints         = [{ key = "data-stack.io/pool", value = "batch", effect = "NO_SCHEDULE" }]
    }
  }

  validation {
    condition     = alltrue([for g in values(var.node_groups) : contains(["ON_DEMAND", "SPOT"], g.capacity_type) && g.min_size <= g.desired_size && g.desired_size <= g.max_size])
    error_message = "capacity_type must be ON_DEMAND or SPOT and min_size <= desired_size <= max_size."
  }
}

variable "access_entries" {
  description = <<-EOT
    IAM principals with cluster access (authentication_mode API; no aws-auth ConfigMap).
    policy: an EKS access policy name (AmazonEKSClusterAdminPolicy, AmazonEKSAdminPolicy,
    AmazonEKSAdminViewPolicy, AmazonEKSViewPolicy); namespaces: [] = cluster-wide.
  EOT
  type = map(object({
    principal_arn = string
    policy        = optional(string, "AmazonEKSClusterAdminPolicy")
    namespaces    = optional(list(string), [])
  }))
  default = {}
}

variable "log_retention_days" {
  description = "Retention of the control-plane logs."
  type        = number
  default     = 90
}

variable "enabled_log_types" {
  description = "Control-plane log types sent to CloudWatch."
  type        = list(string)
  default     = ["api", "audit", "authenticator", "controllerManager", "scheduler"]
}

variable "addon_versions" {
  description = "Pin EKS add-on versions; null = the default version for the cluster version."
  type        = map(string)
  default     = {}
}

variable "deletion_protection" {
  description = "Protect the cluster from deletion (prod)."
  type        = bool
  default     = false
}
