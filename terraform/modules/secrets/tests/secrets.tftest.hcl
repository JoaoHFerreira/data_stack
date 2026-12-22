mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

mock_provider "random" {}

variables {
  project      = "data-stack"
  environment  = "dev"
  placeholders = ["example-credentials"]
}

run "contract_secrets_exist" {
  command = apply

  assert {
    condition = toset(output.db_secret_names) == toset([
      "db-commerce-oltp", "db-commerce-bronze-reader", "db-commerce-debezium",
      "db-operations-oltp", "db-operations-bronze-reader", "db-operations-debezium",
    ])
    error_message = "db-<source>-<user> secrets of RUNTIME_CONTRACT.md §5 expected"
  }

  assert {
    condition     = aws_secretsmanager_secret.this["db-commerce-debezium"].name == "data-stack/dev/db-commerce-debezium" && contains(keys(aws_secretsmanager_secret.this), "example-credentials")
    error_message = "secrets are named <project>/<env>/<k8s secret name>"
  }

  assert {
    condition     = alltrue([for s in aws_secretsmanager_secret.this : s.kms_key_id == aws_kms_key.secrets.arn])
    error_message = "every secret encrypted with the secrets CMK"
  }
}

run "values_never_in_state" {
  command = apply

  assert {
    condition     = alltrue([for v in aws_secretsmanager_secret_version.db : v.secret_string == null && v.secret_string_wo == null && v.secret_string_wo_version == 1])
    error_message = "generated values must only travel through write-only attributes"
  }

  assert {
    condition     = length(aws_secretsmanager_secret_version.generated) == 1
    error_message = "airflow-webserver-secret must get a generated value"
  }
}
