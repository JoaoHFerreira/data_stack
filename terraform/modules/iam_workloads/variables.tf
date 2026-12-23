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

variable "oidc_provider_arn" {
  description = "ARN of the EKS cluster's IAM OIDC provider."
  type        = string
}

variable "oidc_issuer" {
  description = "OIDC issuer without https:// (eks module output oidc_issuer)."
  type        = string
}

variable "lake_bucket_arn" {
  description = "ARN of the lake bucket (lake module output bucket_arn)."
  type        = string
}

variable "lake_kms_key_arn" {
  description = "ARN of the lake KMS key (lake module output kms_key_arn)."
  type        = string
}

variable "lake_prefixes" {
  description = "Top-level prefixes of the lake bucket (lake module output prefixes); every prefix a role names must be one of them."
  type        = list(string)
}

variable "workloads" {
  description = <<-EOT
    Runtime roles of k8s/RUNTIME_CONTRACT.md §2, keyed by role key; the IAM role is named
    <project>-<env>-<key>. S3 access is granted per top-level lake prefix:
      read             s3:GetObject (+ ListBucket limited to the prefix)
      write            Get/Put/DeleteObject + multipart (overwrite, Delta commits, VACUUM)
      write_no_delete  Get/PutObject + multipart (append-only, e.g. Airflow logs)
    service_accounts defaults to [<key>] in <namespace>. extra_policy_json: a policy document
    whose statements are appended (e.g. MSK access for cdc-connect). A workload without any
    permission gets a role without policy (uniform IRSA annotations).
  EOT
  type = map(object({
    namespace         = string
    service_accounts  = optional(list(string))
    read              = optional(list(string), [])
    write             = optional(list(string), [])
    write_no_delete   = optional(list(string), [])
    extra_policy_json = optional(string)
  }))

  default = {
    bronze-runner = { namespace = "data-pipelines", write = ["raw", "bronze"], write_no_delete = ["_runs/bronze"] }
    silver-runner = { namespace = "data-pipelines", read = ["bronze", "_runs/bronze"], write = ["silver", "quarantine", "quality"], write_no_delete = ["_runs/silver"] }
    gold-runner   = { namespace = "data-pipelines", read = ["silver"], write = ["gold"], write_no_delete = ["quality/gold"] }
    # The applier also archives raw change events under bronze/cdc (cdc-applier job specs).
    cdc-applier = { namespace = "cdc", write = ["silver", "_cdc", "bronze/cdc"] }
    # Optional per the contract: read gold for S3/Athena drivers.
    metabase = { namespace = "bi", read = ["gold"] }
    # No AWS permissions; the role exists so the chart's IRSA annotation is uniform.
    oltp-simulator = { namespace = "sources" }
    airflow = {
      namespace = "airflow"
      service_accounts = [
        "airflow-scheduler", "airflow-worker", "airflow-triggerer", "airflow-webserver",
        "airflow-api-server", "airflow-dag-processor",
      ]
      write_no_delete = ["airflow-logs"]
    }
  }

  validation {
    condition     = alltrue([for k in keys(var.workloads) : can(regex("^[a-z][a-z0-9-]{1,40}$", k))])
    error_message = "workload keys must be lowercase Kubernetes-style names."
  }

  validation {
    condition = alltrue(flatten([for w in values(var.workloads) :
    [for p in concat(w.read, w.write, w.write_no_delete) : contains(var.lake_prefixes, split("/", p)[0]) && !endswith(p, "/")]]))
    error_message = "every prefix in read/write/write_no_delete must start with one of var.lake_prefixes (sub-prefixes like bronze/cdc are fine) and not end with /."
  }

}

variable "permissions_boundary_arn" {
  description = "Optional permissions boundary for every workload role."
  type        = string
  default     = null
}
