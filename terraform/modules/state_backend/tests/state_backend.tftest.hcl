mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project     = "data-stack"
  environment = "shared"
}

run "state_bucket_is_versioned_encrypted_private_tls_only" {
  command = apply

  assert {
    condition     = can(regex("^data-stack-shared-tfstate-[0-9a-f]{8}$", aws_s3_bucket.state.bucket))
    error_message = "state bucket naming"
  }

  assert {
    condition     = one(aws_s3_bucket_versioning.state.versioning_configuration).status == "Enabled" && one(aws_s3_bucket_server_side_encryption_configuration.state.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
    error_message = "versioning + SSE-KMS required"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.state.block_public_policy && aws_s3_bucket_public_access_block.state.restrict_public_buckets
    error_message = "public access blocked"
  }

  assert {
    condition     = jsondecode(aws_s3_bucket_policy.state.policy).Statement[0].Condition.Bool["aws:SecureTransport"] == "false"
    error_message = "TLS only"
  }
}
