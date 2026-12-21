terraform {
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # First apply with local state; then uncomment, `terraform init -migrate-state
  # -backend-config=backend.hcl` to move this state into the bucket it created.
  # backend "s3" {}
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = var.project
      Environment = "shared"
      ManagedBy   = "terraform"
      Repository  = var.github_repository
      Stack       = "bootstrap"
    }
  }
}
