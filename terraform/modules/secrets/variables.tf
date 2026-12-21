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

variable "db_users" {
  description = "Application users per source (RUNTIME_CONTRACT.md §5): Secret db-<source>-<user with dashes>, keys username/password. The db-bootstrap Job of the oltp-simulator chart creates them in the databases."
  type        = map(list(string))
  default = {
    commerce   = ["oltp", "bronze_reader", "debezium"]
    operations = ["oltp", "bronze_reader", "debezium"]
  }
}

variable "generated" {
  description = "Other generated secrets: name → key. airflow-webserver-secret is the Airflow chart's webserver secret key."
  type        = map(string)
  default     = { airflow-webserver-secret = "webserver-secret-key" }
}

variable "placeholders" {
  description = "Secrets created empty, whose value an operator sets out of band (aws secretsmanager put-secret-value), e.g. kaggle-credentials."
  type        = list(string)
  default     = ["kaggle-credentials"]
}

variable "rotation" {
  description = "Bump to write new generated values (write-only attributes are only re-sent when this changes)."
  type        = number
  default     = 1
}

variable "recovery_window_days" {
  description = "Recovery window of deleted secrets (0 = immediate, dev only)."
  type        = number
  default     = 7
}
