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

variable "prefixes" {
  description = <<-EOT
    Top-level prefixes of the lake bucket (k8s/RUNTIME_CONTRACT.md §4: raw, bronze, silver,
    gold, _cdc, _runs; plus quarantine, quality and airflow-logs) with their lifecycle. null disables a rule:
      transition_to_ia_days         current objects → STANDARD_IA (>= 30)
      transition_to_glacier_ir_days current objects → GLACIER_IR (> transition_to_ia_days)
      expiration_days               delete current objects (quarantine, logs)
      noncurrent_expiration_days    delete overwritten / deleted versions sooner than
                                    var.noncurrent_expiration_days (the bucket-wide default)
  EOT
  type = map(object({
    transition_to_ia_days         = optional(number)
    transition_to_glacier_ir_days = optional(number)
    expiration_days               = optional(number)
    noncurrent_expiration_days    = optional(number)
  }))

  default = {
    # Landing files (exports) and raw extracts: kept, cheap once nobody reads them.
    raw    = { transition_to_ia_days = 30, transition_to_glacier_ir_days = 90 }
    bronze = { transition_to_ia_days = 30, transition_to_glacier_ir_days = 180 }
    # Delta tables: hot and rewritten often; no transitions (VACUUM removes old files).
    silver = {}
    gold   = {}
    # Rejected rows: kept long enough to investigate and replay.
    quarantine = { expiration_days = 30, noncurrent_expiration_days = 7 }
    # What the quality rules of each run found: a few KB per run, kept to compare over time.
    quality = {}
    # CDC applier checkpoints and change-log archive: must never expire.
    _cdc = {}
    # One small record per run of a job (run_log in the job specs): history, never row values.
    _runs = {}
    # Airflow remote task logs.
    airflow-logs = { expiration_days = 90, noncurrent_expiration_days = 7 }
  }

  validation {
    condition     = alltrue([for k in keys(var.prefixes) : can(regex("^[a-z_][a-z0-9_-]{1,30}$", k))])
    error_message = "prefix keys must be 2-31 lowercase letters, digits, dashes or underscores (no slash)."
  }

  validation {
    condition = alltrue([for b in values(var.prefixes) :
    b.transition_to_ia_days == null || try(b.transition_to_ia_days >= 30, false)])
    error_message = "transition_to_ia_days must be at least 30 (S3 minimum for STANDARD_IA)."
  }

  validation {
    condition = alltrue([for b in values(var.prefixes) :
      b.transition_to_glacier_ir_days == null || b.transition_to_ia_days == null ||
    try(b.transition_to_glacier_ir_days > b.transition_to_ia_days, false)])
    error_message = "transition_to_glacier_ir_days must be greater than transition_to_ia_days."
  }

  validation {
    condition = alltrue([for b in values(var.prefixes) :
      b.expiration_days == null || try(b.expiration_days > max(
        coalesce(b.transition_to_ia_days, 0), coalesce(b.transition_to_glacier_ir_days, 0)
    ), false)])
    error_message = "expiration_days must be greater than every transition day."
  }
}

variable "noncurrent_expiration_days" {
  description = "Bucket-wide: days an overwritten or deleted object version is kept (versioning is always on)."
  type        = number
  default     = 30

  validation {
    condition     = var.noncurrent_expiration_days >= 1
    error_message = "noncurrent_expiration_days must be positive."
  }
}

variable "abort_multipart_days" {
  description = "Bucket-wide: days after which incomplete multipart uploads are aborted."
  type        = number
  default     = 7

  validation {
    condition     = var.abort_multipart_days >= 1
    error_message = "abort_multipart_days must be positive."
  }
}

variable "bucket_suffix" {
  description = <<-EOT
    Suffix that makes the bucket names globally unique. null (default): 8 hex characters
    derived from the account ID and region (stable, does not reveal the account ID).
    "": no suffix (the bucket is then exactly <project>-<env>-lake).
  EOT
  type        = string
  default     = null

  validation {
    condition     = var.bucket_suffix == null || can(regex("^[a-z0-9-]{0,12}$", var.bucket_suffix))
    error_message = "bucket_suffix must be at most 12 lowercase letters, digits or dashes."
  }
}

variable "force_destroy" {
  description = "Allow destroying the buckets with objects in them (dev only; keep false in prod)."
  type        = bool
  default     = false
}

variable "kms_deletion_window_days" {
  description = "Waiting period before the lake KMS key is deleted after a destroy."
  type        = number
  default     = 30

  validation {
    condition     = var.kms_deletion_window_days >= 7 && var.kms_deletion_window_days <= 30
    error_message = "kms_deletion_window_days must be between 7 and 30."
  }
}

variable "access_log_retention_days" {
  description = "Days the S3 server access logs are kept."
  type        = number
  default     = 365

  validation {
    condition     = var.access_log_retention_days >= 1
    error_message = "access_log_retention_days must be positive."
  }
}

variable "kms_admin_principal_arns" {
  description = "Extra IAM principals allowed to administer (not use) the lake KMS key. The account root is always an administrator."
  type        = list(string)
  default     = []
}
