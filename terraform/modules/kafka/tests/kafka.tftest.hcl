mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project     = "data-stack"
  environment = "dev"
}

run "strimzi_default_creates_nothing" {
  command = apply

  assert {
    condition     = length(aws_msk_serverless_cluster.this) == 0 && length(aws_msk_cluster.this) == 0 && length(aws_security_group.msk) == 0
    error_message = "strimzi mode must not create AWS resources"
  }

  assert {
    condition     = output.bootstrap_servers == "cdc-kafka-bootstrap.cdc.svc.cluster.local:9092" && !output.external && output.client_policy_json == null
    error_message = "strimzi mode exposes the contract's in-cluster bootstrap"
  }
}

run "msk_serverless_with_iam_auth" {
  command = apply
  variables {
    mode                       = "msk_serverless"
    vpc_id                     = "vpc-1"
    subnet_ids                 = ["subnet-a", "subnet-b"]
    allowed_security_group_ids = ["sg-eks"]
  }

  assert {
    condition     = one(one(one(aws_msk_serverless_cluster.this[0].client_authentication).sasl).iam).enabled && aws_msk_serverless_cluster.this[0].cluster_name == "data-stack-dev-kafka"
    error_message = "MSK serverless with IAM auth"
  }

  assert {
    condition     = aws_vpc_security_group_ingress_rule.msk["sg-eks"].from_port == 9098 && output.security_protocol == "SASL_SSL"
    error_message = "only 9098 (IAM/TLS) from the cluster SG"
  }

  assert {
    condition     = alltrue([for r in jsondecode(output.client_policy_json).Statement[1].Resource : can(regex(":(topic|group)/mock/[^/]+/(cdc|_cdc)", r))])
    error_message = "client policy limited to cdc topics and groups"
  }
}

run "msk_provisioned_encrypted" {
  command = apply
  variables {
    mode       = "msk_provisioned"
    vpc_id     = "vpc-1"
    subnet_ids = ["subnet-a", "subnet-b", "subnet-c"]
  }

  assert {
    condition = (one(one(aws_msk_cluster.this[0].encryption_info).encryption_in_transit).client_broker == "TLS" &&
      !one(aws_msk_cluster.this[0].client_authentication).unauthenticated &&
    aws_msk_cluster.this[0].number_of_broker_nodes == 3)
    error_message = "provisioned MSK: TLS only, no unauthenticated access, one broker per subnet"
  }
}

run "rejects_unknown_mode" {
  command = plan
  variables {
    mode = "confluent"
  }
  expect_failures = [var.mode]
}
