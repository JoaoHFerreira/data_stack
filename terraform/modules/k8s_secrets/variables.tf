variable "secret_arns" {
  description = "Secrets Manager ARN per Kubernetes Secret name with JSON keys to copy (secrets module output secret_arns, generated ones only)."
  type        = map(string)
}

variable "namespaces" {
  description = "Namespaces per Secret name (RUNTIME_CONTRACT.md §5). Names not listed go to the default_namespace."
  type        = map(list(string))
  default = {
    db-commerce-oltp            = ["sources"]
    db-operations-oltp          = ["sources"]
    db-commerce-bronze-reader   = ["data-pipelines", "bi"]
    db-operations-bronze-reader = ["data-pipelines", "bi"]
    db-commerce-debezium        = ["cdc"]
    db-operations-debezium      = ["cdc"]
    airflow-webserver-secret    = ["airflow"]
  }
}

variable "default_namespace" {
  description = "Namespace of Secrets without an entry in namespaces."
  type        = string
  default     = "data-pipelines"
}

variable "rds_master_secret_arns" {
  description = "RDS-managed master secret ARN per instance (databases output master_secret_arns)."
  type        = map(string)
}

variable "admin_secrets" {
  description = "Instance → Kubernetes Secret with its master credentials (used only by the db-bootstrap Job)."
  type        = map(string)
  default     = { commerce = "db-commerce-admin", operations = "db-operations-admin" }
}

variable "platform_db" {
  description = "Application database instance for Airflow (database airflow) and Metabase (database metabase)."
  type = object({
    instance = string
    host     = string
    port     = number
  })
  default = null
}

variable "metabase_database" {
  description = "Database name of Metabase's application DB on the platform instance."
  type        = string
  default     = "metabase"
}

variable "revision" {
  description = "Bump to re-copy every value (write-only data is only re-sent when this changes)."
  type        = number
  default     = 1
}

variable "namespaces_ready" {
  description = "Any value that is known only once the namespaces exist (platform output runtime_id): orders this module after pipeline-runtime."
  type        = string
}

variable "labels" {
  description = "Labels on every Secret."
  type        = map(string)
  default     = { "app.kubernetes.io/managed-by" = "terraform", "app.kubernetes.io/part-of" = "data-stack" }
}

variable "strict_json" {
  description = "Fail when a secret value is not JSON. Set to false ONLY in unit tests: terraform test cannot mock ephemeral resources (their values are random there)."
  type        = bool
  default     = true
}
