mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project     = "data-stack"
  environment = "dev"
}

run "one_immutable_scanned_encrypted_repository_per_image" {
  command = apply

  assert {
    condition     = length(aws_ecr_repository.this) == 11 && contains(keys(aws_ecr_repository.this), "cdc-applier") && aws_ecr_repository.this["duckdb-bronze"].name == "data-stack-dev/duckdb-bronze"
    error_message = "repositories must be named <project>-<env>/<image>"
  }

  assert {
    condition     = alltrue([for r in aws_ecr_repository.this : r.image_tag_mutability == "IMMUTABLE"])
    error_message = "tags must be immutable"
  }

  assert {
    condition     = alltrue([for r in aws_ecr_repository.this : one(r.image_scanning_configuration).scan_on_push])
    error_message = "scan on push must be on"
  }

  assert {
    condition     = alltrue([for r in aws_ecr_repository.this : one(r.encryption_configuration).encryption_type == "KMS" && !r.force_delete])
    error_message = "repositories must be KMS encrypted and not force-deleted by default"
  }

  assert {
    condition     = output.image_registry == "123456789012.dkr.ecr.us-east-1.amazonaws.com/data-stack-dev"
    error_message = "image_registry must be <account>.dkr.ecr.<region>.amazonaws.com/<project>-<env> (contract §8)"
  }
}

run "lifecycle_expires_untagged_and_old_images" {
  command = apply

  assert {
    condition = alltrue([for p in aws_ecr_lifecycle_policy.this :
      jsondecode(p.policy).rules[0].selection.tagStatus == "untagged" && jsondecode(p.policy).rules[0].selection.countNumber == 7 &&
    jsondecode(p.policy).rules[1].selection.tagStatus == "any" && jsondecode(p.policy).rules[1].selection.countNumber == 50])
    error_message = "lifecycle: untagged after 7 days, keep the last 50 images"
  }

  assert {
    condition     = length(aws_ecr_repository_policy.pull) == 0
    error_message = "no repository policy unless cross-account pull is requested"
  }
}
