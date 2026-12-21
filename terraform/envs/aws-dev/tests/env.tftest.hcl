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

run "tfvars_plan" {
  command = plan
  variables {
    enable_platform = false
  }

  assert {
    condition     = module.stack.cluster_name == "data-stack-${var.environment}-eks"
    error_message = "cluster naming"
  }
}
