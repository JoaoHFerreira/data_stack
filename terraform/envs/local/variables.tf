variable "cluster_name" {
  description = "kind cluster name."
  type        = string
  default     = "data-stack"
}

variable "workers" {
  description = "kind worker nodes."
  type        = number
  default     = 0
}

variable "mount_repository" {
  description = "Mount the repository at /data-stack in the node (Airflow localDags)."
  type        = bool
  default     = true
}

variable "releases" {
  description = "Releases to install. Default: the light set (runtime, MinIO, OLTP sources). kafka/cdc_applier/airflow/trino/metabase/observability need images and more RAM."
  type        = any
  default = {
    minio          = true
    oltp_simulator = true
    kafka          = false
    cdc_applier    = false
    airflow        = false
    trino          = false
    metabase       = false
    observability  = false
  }
}

variable "release_overrides" {
  description = "Extra values per release."
  type        = any
  default     = {}
}

variable "image_tag" {
  description = "Tag of our images loaded with kind load (null: the tag in each chart's values-local.yaml)."
  type        = string
  default     = null
}

variable "kubeconfig_path" {
  description = "kubeconfig file written by kind (null: merged into ~/.kube/config)."
  type        = string
  default     = null
}
