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

variable "mode" {
  description = "strimzi (default: Kafka in the cluster via the k8s kafka chart, nothing created here), msk_serverless or msk_provisioned."
  type        = string
  default     = "strimzi"

  validation {
    condition     = contains(["strimzi", "msk_serverless", "msk_provisioned"], var.mode)
    error_message = "mode must be strimzi, msk_serverless or msk_provisioned."
  }
}

variable "vpc_id" {
  description = "VPC for MSK (unused with strimzi)."
  type        = string
  default     = null
}

variable "subnet_ids" {
  description = "Private subnets for MSK brokers (one per AZ)."
  type        = list(string)
  default     = []
}

variable "allowed_security_group_ids" {
  description = "Security groups allowed to reach the brokers (the EKS cluster SG)."
  type        = list(string)
  default     = []
}

variable "kafka_version" {
  description = "Kafka version for msk_provisioned."
  type        = string
  default     = "3.9.x"
}

variable "broker_instance_type" {
  description = "Broker instance type for msk_provisioned."
  type        = string
  default     = "kafka.m7g.large"
}

variable "broker_volume_gb" {
  description = "EBS volume per broker for msk_provisioned."
  type        = number
  default     = 100
}

variable "strimzi_bootstrap" {
  description = "Bootstrap of the in-cluster Kafka (RUNTIME_CONTRACT.md §6)."
  type        = string
  default     = "cdc-kafka-bootstrap.cdc.svc.cluster.local:9092"
}
