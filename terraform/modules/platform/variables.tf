variable "environment" {
  description = "Environment name (local, dev, prod, ...)."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{1,9}$", var.environment))
    error_message = "environment must be 2-10 lowercase letters or digits, starting with a letter."
  }
}


variable "target" {
  description = "local (kind + MinIO) or aws (EKS + S3): selects values-<target>.yaml of each chart."
  type        = string

  validation {
    condition     = contains(["local", "aws"], var.target)
    error_message = "target must be local or aws."
  }
}

variable "charts_dir" {
  description = "Directory of the k8s/ charts. Run `make -C k8s deps` first (airflow, kafka and observability have upstream dependencies)."
  type        = string
  default     = null
}

variable "releases" {
  description = "Which releases to install (install order of k8s/README.md is enforced with depends_on). minio and trino are forced off on aws; trino is off unless asked for."
  type = object({
    minio          = optional(bool, true)
    oltp_simulator = optional(bool, true)
    kafka          = optional(bool, true)
    cdc_applier    = optional(bool, true)
    airflow        = optional(bool, true)
    trino          = optional(bool, false)
    metabase       = optional(bool, true)
    observability  = optional(bool, true)
  })
  default = {}
}

variable "image_registry" {
  description = "global.imageRegistry / DAG_FACTORY_IMAGE_REGISTRY: \"\" locally (kind load), the ECR prefix in AWS."
  type        = string
  default     = ""
}

variable "image_tag" {
  description = "Tag of our images (oltp-simulator, cdc-applier, cdc-connect-strimzi). null: the tag in the chart's values-<target>.yaml."
  type        = string
  default     = null
}

variable "lake" {
  description = "Lake settings for lake-config (RUNTIME_CONTRACT.md §4). endpoint/allow_http/url_style only locally."
  type = object({
    bucket     = string
    region     = optional(string, "us-east-1")
    endpoint   = optional(string, "")
    allow_http = optional(bool, false)
    url_style  = optional(string, "vhost")
  })
}

variable "role_arns" {
  description = "IRSA role ARN per service account key (iam_workloads output role_arns; empty locally)."
  type        = map(string)
  default     = {}
}

variable "databases" {
  description = "External database hosts (aws: RDS endpoints) for the oltp-simulator chart; null locally (StatefulSets)."
  type = object({
    commerce_host   = string
    operations_host = string
  })
  default = null
}

variable "kafka" {
  description = "External Kafka (MSK): bootstrap servers and protocol; null = Strimzi in the cluster."
  type = object({
    bootstrap_servers = string
    security_protocol = optional(string, "SASL_SSL")
  })
  default = null
}

variable "release_overrides" {
  description = "Extra values per release (runtime, minio, oltp, kafka, cdc-applier, airflow, trino, metabase, observability), merged last."
  # any, not map(any): each release has values of a different shape.
  type    = any
  default = {}

  validation {
    condition     = length(setsubtract(keys(var.release_overrides), ["runtime", "minio", "oltp", "kafka", "cdc-applier", "airflow", "trino", "metabase", "observability"])) == 0
    error_message = "release_overrides keys: runtime, minio, oltp, kafka, cdc-applier, airflow, trino, metabase, observability."
  }
}

variable "wait" {
  description = "Wait for releases to become ready (oltp-simulator never waits: its hook Jobs are the gate)."
  type        = bool
  default     = true
}

variable "timeout_seconds" {
  description = "Helm timeout per release."
  type        = number
  default     = 900
}

variable "secrets_ready" {
  description = "k8s_secrets output ready (aws): releases that read db-*/airflow/metabase Secrets wait for it. \"none\" locally (charts create their own)."
  type        = string
  default     = "none"
}

variable "image_tags" {
  description = "Per-image tag overrides, e.g. { cdc-applier = \"1.2.0\" } (release tags <component>/vX.Y.Z). Falls back to image_tag."
  type        = map(string)
  default     = {}
}
