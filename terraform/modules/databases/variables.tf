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

variable "vpc_id" {
  description = "VPC of the databases."
  type        = string
}

variable "subnet_ids" {
  description = "Isolated database subnets (network module output database_subnet_ids)."
  type        = list(string)
}

variable "allowed_security_group_ids" {
  description = "Security groups allowed to connect (the EKS cluster security group)."
  type        = list(string)
  default     = []
}

variable "instances" {
  description = <<-EOT
    RDS instances keyed by source name (k8s/RUNTIME_CONTRACT.md §5: commerce = Postgres,
    operations = MySQL; platform = Postgres for the Airflow and Metabase application DBs).
    The master password is managed by RDS in Secrets Manager (never in Terraform state).
  EOT
  type = map(object({
    engine                = string # postgres | mysql
    engine_version        = optional(string)
    database              = string
    instance_class        = optional(string, "db.t4g.medium")
    allocated_storage     = optional(number, 20)
    max_allocated_storage = optional(number, 100)
    multi_az              = optional(bool, false)
    cdc                   = optional(bool, true) # logical replication / binlog settings
  }))

  default = {
    commerce   = { engine = "postgres", database = "commerce" }
    operations = { engine = "mysql", database = "operations" }
    platform   = { engine = "postgres", database = "airflow", cdc = false, instance_class = "db.t4g.small" }
  }

  validation {
    condition     = alltrue([for i in values(var.instances) : contains(["postgres", "mysql"], i.engine)])
    error_message = "engine must be postgres or mysql."
  }
}

variable "postgres_version" {
  description = "Default PostgreSQL major version (RDS picks the latest minor)."
  type        = string
  default     = "16"
}

variable "mysql_version" {
  description = "Default MySQL version."
  type        = string
  default     = "8.0"
}

variable "backup_retention_days" {
  description = "Automated backup retention. MySQL binlogs (CDC) exist only when > 0."
  type        = number
  default     = 7

  validation {
    condition     = var.backup_retention_days >= 1 && var.backup_retention_days <= 35
    error_message = "backup_retention_days must be 1-35 (binlogs require backups)."
  }
}

variable "deletion_protection" {
  description = "Deletion protection and final snapshots (prod)."
  type        = bool
  default     = false
}

variable "performance_insights" {
  description = "Enable Performance Insights (not available on the smallest classes)."
  type        = bool
  default     = false
}

variable "monitoring_interval" {
  description = "Enhanced monitoring interval in seconds (0 disables)."
  type        = number
  default     = 60

  validation {
    condition     = contains([0, 1, 5, 10, 15, 30, 60], var.monitoring_interval)
    error_message = "monitoring_interval must be one of 0, 1, 5, 10, 15, 30, 60."
  }
}
