# Composition test: every module wired together with mocked providers.
mock_provider "aws" {
  source = "../../tests/mocks/aws"
  mock_resource "aws_db_instance" {
    defaults = {
      address            = "db.mock.us-east-1.rds.amazonaws.com"
      master_user_secret = [{ kms_key_id = "k", secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds!db-mock", secret_status = "active" }]
    }
  }
}
mock_provider "helm" {}
mock_provider "kubernetes" {}
mock_provider "random" {}

variables {
  project     = "data-stack"
  environment = "dev"
}

run "first_apply_without_platform" {
  command = apply
  variables {
    enable_platform = false
  }

  assert {
    condition     = output.cluster_name == "data-stack-dev-eks" && can(regex("^data-stack-dev-lake-[0-9a-f]{8}$", output.lake_bucket))
    error_message = "naming <project>-<env>-<component>"
  }

  assert {
    condition     = output.role_arns["bronze-runner"] != "" && !contains(keys(output.role_arns), "cdc-connect")
    error_message = "IRSA roles for the contract service accounts (no cdc-connect with Strimzi)"
  }

  # This module names the rights itself, so the tests of iam_workloads do not see a right that is missing here.
  assert {
    condition     = strcontains(module.iam_workloads.policies["gold-runner"], "/quality/gold/*\"")
    error_message = "gold-runner must be able to store the results of its rules"
  }

  assert {
    condition     = output.image_registry == "123456789012.dkr.ecr.us-east-1.amazonaws.com/data-stack-dev"
    error_message = "ECR prefix"
  }
}

run "msk_adds_cdc_connect_role" {
  command = apply
  variables {
    enable_platform = false
    kafka_mode      = "msk_serverless"
  }

  assert {
    condition     = contains(keys(output.role_arns), "cdc-connect")
    error_message = "MSK IAM auth needs a cdc-connect role"
  }
}
