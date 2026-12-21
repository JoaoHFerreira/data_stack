mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

mock_provider "kubernetes" {}

variables {
  secret_arns = {
    db-commerce-debezium      = "arn:aws:secretsmanager:us-east-1:123456789012:secret:data-stack/dev/db-commerce-debezium"
    db-commerce-bronze-reader = "arn:aws:secretsmanager:us-east-1:123456789012:secret:data-stack/dev/db-commerce-bronze-reader"
    airflow-webserver-secret  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:data-stack/dev/airflow-webserver-secret"
  }
  rds_master_secret_arns = {
    commerce   = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds!db-1"
    operations = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds!db-2"
    platform   = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds!db-3"
  }
  platform_db      = { instance = "platform", host = "platform.rds.example", port = 5432 }
  namespaces_ready = "runtime-1"
  # Ephemeral resources cannot be mocked yet: their values are random under mock_provider.
  strict_json = false
}

run "secrets_land_in_contract_namespaces" {
  command = apply

  assert {
    condition = toset(output.secrets) == toset([
      "cdc/db-commerce-debezium", "data-pipelines/db-commerce-bronze-reader", "bi/db-commerce-bronze-reader",
      "airflow/airflow-webserver-secret", "sources/db-commerce-admin", "sources/db-operations-admin",
      "airflow/airflow-metadata", "bi/metabase-appdb",
    ])
    error_message = "secrets must be in the namespaces of RUNTIME_CONTRACT.md §5"
  }

  assert {
    condition     = alltrue([for s in kubernetes_secret_v1.app : s.data == null || length(coalesce(s.data, {})) == 0])
    error_message = "secret values must only be written through data_wo"
  }

  assert {
    condition     = kubernetes_secret_v1.airflow_metadata[0].data_wo == null
    error_message = "write-only data is never persisted"
  }
}
