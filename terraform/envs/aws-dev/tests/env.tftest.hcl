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

run "misspelled_stack_key_is_refused" {
  command = plan
  variables {
    enable_platform = false
    stack           = { az_count = 2, deletion_protecton = true }
  }

  expect_failures = [var.stack]
}

run "every_stack_key_is_accepted" {
  command = plan
  variables {
    enable_platform = false
    stack = {
      vpc_cidr            = "10.60.0.0/16"
      az_count            = 2
      single_nat_gateway  = false
      kubernetes_version  = "1.34"
      node_groups         = { system = { instance_types = ["t3.large"], min_size = 1, max_size = 2, desired_size = 1 } }
      db_multi_az         = true
      db_instance_class   = "db.m7g.large"
      deletion_protection = true
      kafka_mode          = "strimzi"
      releases            = {}
      release_overrides   = {}
    }
  }

  assert {
    condition     = toset(keys(var.stack)) == toset(local.stack_keys)
    error_message = "This run must set every key of modules/aws_stack/stack_keys.json."
  }
}

run "stack_keys_are_the_ones_main_reads" {
  command = plan
  variables {
    enable_platform = false
  }

  # Both halves: the list equals the lookup() keys, and main.tf reads stack in no other way.
  assert {
    condition = (
      toset(flatten(regexall("lookup\\(var\\.stack, \"([^\"]+)\"", file("main.tf")))) == toset(local.stack_keys) &&
      length(regexall("var\\.stack\\b", file("main.tf"))) == length(regexall("lookup\\(var\\.stack, \"", file("main.tf")))
    )
    error_message = "main.tf must read stack only as lookup(var.stack, \"<key>\", <default>), with the keys of modules/aws_stack/stack_keys.json."
  }
}
