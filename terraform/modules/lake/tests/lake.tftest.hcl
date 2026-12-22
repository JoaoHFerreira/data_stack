# Unit tests: `terraform test` with a mocked AWS provider (no credentials, no network).

mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project     = "data-stack"
  environment = "dev"
  tags        = { Owner = "data-platform" }
}

run "naming_tags_and_uris" {
  command = apply

  assert {
    condition     = can(regex("^data-stack-dev-lake-[0-9a-f]{8}$", aws_s3_bucket.lake.bucket))
    error_message = "lake bucket must be named <project>-<env>-lake-<suffix>"
  }

  assert {
    condition     = output.uris["bronze"] == "s3://${aws_s3_bucket.lake.bucket}/bronze" && output.uris["_cdc"] == "s3://${aws_s3_bucket.lake.bucket}/_cdc"
    error_message = "uris must be s3://<bucket>/<prefix>"
  }

  assert {
    condition     = toset(output.prefixes) == toset(["raw", "bronze", "silver", "gold", "quarantine", "quality", "_cdc", "_runs", "airflow-logs"])
    error_message = "contract prefixes (raw, bronze, silver, gold, _cdc, _runs) plus quarantine, quality and airflow-logs expected"
  }

  assert {
    condition = alltrue([for t in [aws_s3_bucket.lake.tags, aws_s3_bucket.access_logs.tags, aws_kms_key.lake.tags] :
    t["Project"] == "data-stack" && t["Environment"] == "dev" && t["Component"] == "lake" && t["ManagedBy"] == "terraform" && t["Owner"] == "data-platform"])
    error_message = "standard and extra tags must be on every taggable resource"
  }

  assert {
    condition     = !aws_s3_bucket.lake.force_destroy && !aws_s3_bucket.access_logs.force_destroy
    error_message = "force_destroy must default to false"
  }
}

run "encryption_is_sse_kms_with_rotating_key" {
  command = apply

  assert {
    condition = (
      one(aws_s3_bucket_server_side_encryption_configuration.lake.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms" &&
      one(aws_s3_bucket_server_side_encryption_configuration.lake.rule).apply_server_side_encryption_by_default[0].kms_master_key_id == aws_kms_key.lake.arn &&
      one(aws_s3_bucket_server_side_encryption_configuration.lake.rule).bucket_key_enabled
    )
    error_message = "the lake bucket must use SSE-KMS with the lake key and an S3 Bucket Key"
  }

  assert {
    condition     = aws_kms_key.lake.enable_key_rotation && aws_kms_key.lake.deletion_window_in_days == 30
    error_message = "KMS key rotation must be on, with a 30-day deletion window by default"
  }

  assert {
    condition     = aws_kms_alias.lake.name == "alias/data-stack-dev-lake"
    error_message = "KMS alias must be alias/<project>-<env>-lake"
  }

  assert {
    condition     = one(aws_s3_bucket_versioning.lake.versioning_configuration).status == "Enabled" && one(aws_s3_bucket_versioning.access_logs.versioning_configuration).status == "Enabled"
    error_message = "versioning must be enabled"
  }
}

run "public_access_is_blocked" {
  command = apply

  assert {
    condition = alltrue([for p in [aws_s3_bucket_public_access_block.lake, aws_s3_bucket_public_access_block.access_logs] :
    p.block_public_acls && p.block_public_policy && p.ignore_public_acls && p.restrict_public_buckets])
    error_message = "all four public access block settings must be true on both buckets"
  }

  assert {
    condition     = one(aws_s3_bucket_ownership_controls.lake.rule).object_ownership == "BucketOwnerEnforced" && one(aws_s3_bucket_ownership_controls.access_logs.rule).object_ownership == "BucketOwnerEnforced"
    error_message = "ACLs must be disabled (BucketOwnerEnforced)"
  }
}

run "bucket_policy_enforces_tls_and_kms" {
  command = apply

  assert {
    condition = anytrue([for s in jsondecode(aws_s3_bucket_policy.lake.policy).Statement :
      s.Effect == "Deny" && s.Principal == "*" && s.Action == "s3:*" && s.Condition.Bool["aws:SecureTransport"] == "false" &&
      toset(s.Resource) == toset(["arn:aws:s3:::${aws_s3_bucket.lake.bucket}", "arn:aws:s3:::${aws_s3_bucket.lake.bucket}/*"])
    if s.Sid == "DenyInsecureTransport"])
    error_message = "the lake bucket policy must deny non-TLS requests on the bucket and its objects"
  }

  assert {
    condition = anytrue([for s in jsondecode(aws_s3_bucket_policy.lake.policy).Statement :
    s.Effect == "Deny" && s.Condition.NumericLessThan["s3:TlsVersion"] == "1.2" if s.Sid == "DenyOutdatedTls"])
    error_message = "the lake bucket policy must deny TLS < 1.2"
  }

  assert {
    condition = anytrue([for s in jsondecode(aws_s3_bucket_policy.lake.policy).Statement :
      s.Effect == "Deny" && s.Condition.StringNotEquals["s3:x-amz-server-side-encryption-aws-kms-key-id"] == aws_kms_key.lake.arn &&
    s.Condition.Null["s3:x-amz-server-side-encryption-aws-kms-key-id"] == "false" if s.Sid == "DenyOtherKmsKeys"])
    error_message = "the lake bucket policy must deny explicit other KMS keys (but not absent headers)"
  }

  assert {
    condition = anytrue([for s in jsondecode(aws_s3_bucket_policy.access_logs.policy).Statement :
    s.Effect == "Deny" && s.Condition.Bool["aws:SecureTransport"] == "false" if s.Sid == "DenyInsecureTransport"])
    error_message = "the access logs bucket must deny non-TLS requests"
  }

  assert {
    condition = anytrue([for s in jsondecode(aws_s3_bucket_policy.access_logs.policy).Statement :
      s.Effect == "Allow" && s.Principal.Service == "logging.s3.amazonaws.com" &&
      s.Condition.StringEquals["aws:SourceAccount"] == "123456789012" &&
    s.Condition.ArnLike["aws:SourceArn"] == "arn:aws:s3:::${aws_s3_bucket.lake.bucket}"])
    error_message = "only S3 logging of the lake bucket in this account may write access logs"
  }
}

run "lifecycle_rules_per_prefix" {
  command = apply

  assert {
    condition = anytrue([for r in aws_s3_bucket_lifecycle_configuration.lake.rule :
      r.id == "all-objects" && length(r.filter) == 1 &&
      try(one(r.abort_incomplete_multipart_upload).days_after_initiation, 0) == 7 &&
    try(one(r.noncurrent_version_expiration).noncurrent_days, 0) == 30])
    error_message = "a bucket-wide rule must abort multipart uploads after 7 days and expire noncurrent versions after 30"
  }

  assert {
    condition = anytrue([for r in aws_s3_bucket_lifecycle_configuration.lake.rule :
    one(r.filter).prefix == "quarantine/" && try(one(r.expiration).days, 0) == 30])
    error_message = "quarantine/ must expire after 30 days"
  }

  assert {
    condition = alltrue([for r in aws_s3_bucket_lifecycle_configuration.lake.rule :
    !anytrue([for f in r.filter : startswith(coalesce(f.prefix, "/"), "quality/")])])
    error_message = "quality/ must have no lifecycle rule: it is the history of the quality rules"
  }

  assert {
    condition = anytrue([for r in aws_s3_bucket_lifecycle_configuration.lake.rule :
    one(r.filter).prefix == "airflow-logs/" && try(one(r.expiration).days, 0) == 90])
    error_message = "airflow-logs/ must expire after 90 days"
  }

  assert {
    condition = anytrue([for r in aws_s3_bucket_lifecycle_configuration.lake.rule :
      one(r.filter).prefix == "bronze/" &&
    toset([for t in r.transition : "${t.storage_class}@${t.days}"]) == toset(["STANDARD_IA@30", "GLACIER_IR@180"])])
    error_message = "bronze/ must move to STANDARD_IA at 30 days and GLACIER_IR at 180 days"
  }

  assert {
    condition = alltrue([for r in aws_s3_bucket_lifecycle_configuration.lake.rule :
    !contains(["prefix-silver", "prefix-gold", "prefix-_cdc"], r.id)])
    error_message = "silver/, gold/ (Delta tables) and _cdc/ (checkpoints) must have no prefix rule (never expire)"
  }

  assert {
    condition     = one(aws_s3_bucket_lifecycle_configuration.access_logs.rule).expiration[0].days == 365
    error_message = "access logs must expire after 365 days by default"
  }
}

run "access_logging" {
  command = apply

  assert {
    condition     = aws_s3_bucket_logging.lake.target_bucket == aws_s3_bucket.access_logs.id
    error_message = "the lake bucket must log to the access logs bucket"
  }

  assert {
    condition     = one(aws_s3_bucket_server_side_encryption_configuration.access_logs.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "AES256"
    error_message = "the access logs bucket must use SSE-S3 (S3 logging does not support SSE-KMS targets)"
  }
}

run "no_suffix" {
  command = plan

  variables {
    bucket_suffix = ""
  }

  assert {
    condition     = aws_s3_bucket.lake.bucket == "data-stack-dev-lake" && aws_s3_bucket.access_logs.bucket == "data-stack-dev-s3-access-logs"
    error_message = "an empty suffix must produce exactly <project>-<env>-lake"
  }
}

run "rejects_short_ia_transition" {
  command = plan

  variables {
    prefixes = { bronze = { transition_to_ia_days = 10 } }
  }

  expect_failures = [var.prefixes]
}

run "rejects_prefix_with_slash" {
  command = plan

  variables {
    prefixes = { "bronze/x" = {} }
  }

  expect_failures = [var.prefixes]
}

run "rejects_bad_environment_name" {
  command = plan

  variables {
    environment = "Prod_1"
  }

  expect_failures = [var.environment]
}
