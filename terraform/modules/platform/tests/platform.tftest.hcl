# Uses the real charts of k8s/charts (values files are read), with a mocked helm provider.
mock_provider "helm" {}

variables {
  environment = "dev"
  target      = "aws"
  lake        = { bucket = "data-stack-dev-lake-1a2b3c4d", region = "eu-west-1" }
  role_arns = {
    bronze-runner = "arn:aws:iam::123456789012:role/data-stack-dev-bronze-runner"
    cdc-applier   = "arn:aws:iam::123456789012:role/data-stack-dev-cdc-applier"
    airflow       = "arn:aws:iam::123456789012:role/data-stack-dev-airflow"
  }
  image_registry = "123456789012.dkr.ecr.eu-west-1.amazonaws.com/data-stack-dev"
  image_tag      = "1.2.3"
  databases      = { commerce_host = "commerce.rds.example", operations_host = "operations.rds.example" }
}

run "aws_releases_in_contract_order" {
  command = apply

  assert {
    condition     = output.releases == { runtime = "default", oltp = "sources", kafka = "cdc", "cdc-applier" = "cdc", airflow = "airflow", metabase = "bi" }
    error_message = "every AWS release in its contract namespace; no MinIO on AWS"
  }

  assert {
    condition     = !helm_release.oltp[0].wait
    error_message = "oltp-simulator must be installed without --wait"
  }

  assert {
    condition     = startswith(helm_release.runtime.values[0], file("../../../k8s/charts/pipeline-runtime/values-aws.yaml"))
    error_message = "values-aws.yaml comes first"
  }
}

run "computed_values_carry_terraform_outputs" {
  command = apply

  assert {
    condition     = output.computed_values.runtime.serviceAccounts["bronze-runner"].roleArn == var.role_arns["bronze-runner"] && output.computed_values.runtime.serviceAccounts["gold-runner"].roleArn == ""
    error_message = "IRSA role ARNs flow into serviceAccounts.<name>.roleArn"
  }

  assert {
    condition     = output.computed_values.runtime.lake.bucket == "data-stack-dev-lake-1a2b3c4d" && !contains(keys(output.computed_values.runtime.lake), "endpoint")
    error_message = "lake bucket from Terraform; no endpoint key in AWS"
  }

  assert {
    condition     = output.computed_values.oltp.postgres.external.host == "commerce.rds.example" && !output.computed_values.oltp.mysql.enabled
    error_message = "RDS hosts replace the in-cluster databases"
  }

  assert {
    condition     = length(regexall("s3://lake/", jsonencode(output.computed_values["cdc-applier"].jobs))) == 0 && length(regexall("s3://data-stack-dev-lake-1a2b3c4d/silver/", jsonencode(output.computed_values["cdc-applier"].jobs))) > 0
    error_message = "applier job specs must point at the environment's bucket"
  }

  assert {
    condition     = output.computed_values.airflow.airflow.scheduler.serviceAccount.annotations["eks.amazonaws.com/role-arn"] == var.role_arns["airflow"]
    error_message = "airflow service accounts carry the airflow IRSA role"
  }

  assert {
    condition     = output.computed_values.kafka.connect.image == "123456789012.dkr.ecr.eu-west-1.amazonaws.com/data-stack-dev/cdc-connect-strimzi:1.2.3"
    error_message = "the Connect image comes from ECR"
  }
}

run "msk_switch" {
  command = apply
  variables {
    kafka = { bootstrap_servers = "b-1.msk.example:9098" }
  }

  assert {
    condition     = output.computed_values.kafka.external.enabled && output.computed_values.kafka.external.bootstrapServers == "b-1.msk.example:9098"
    error_message = "MSK: kafka chart in external mode"
  }

  assert {
    condition     = length(regexall("b-1.msk.example:9098", jsonencode(output.computed_values["cdc-applier"].jobs))) > 0
    error_message = "applier jobs use the MSK brokers"
  }
}

run "local_target" {
  command = apply
  variables {
    environment    = "local"
    target         = "local"
    lake           = { bucket = "lake", endpoint = "http://minio.lake.svc.cluster.local:9000", allow_http = true, url_style = "path" }
    role_arns      = {}
    image_registry = ""
    image_tag      = null
    databases      = null
    releases       = { kafka = false, cdc_applier = false, airflow = false, metabase = false }
  }

  assert {
    condition     = output.releases == { runtime = "default", minio = "lake", oltp = "sources" }
    error_message = "local: runtime, MinIO and the OLTP sources"
  }

  assert {
    condition     = output.computed_values.runtime.lake.endpoint == "http://minio.lake.svc.cluster.local:9000" && !contains(keys(output.computed_values.oltp), "postgres")
    error_message = "local: MinIO endpoint, in-cluster databases"
  }
}

run "release_overrides_are_merged_last" {
  command = apply
  variables {
    release_overrides = {
      oltp  = { seed = { enabled = false }, workload = { enabled = false } }
      kafka = { replicas = 1 }
    }
  }

  assert {
    condition     = yamldecode(helm_release.oltp[0].values[2]) == { seed = { enabled = false }, workload = { enabled = false } }
    error_message = "the override of a release is its last values document"
  }

  assert {
    condition     = yamldecode(helm_release.runtime.values[2]) == null
    error_message = "a release without override gets an empty document"
  }
}

run "rejects_unknown_release_override" {
  command = plan
  variables {
    release_overrides = { oltp_simulator = { seed = { enabled = false } } }
  }
  expect_failures = [var.release_overrides]
}

run "rejects_unknown_target" {
  command = plan
  variables {
    target = "gcp"
  }
  expect_failures = [var.target]
}
