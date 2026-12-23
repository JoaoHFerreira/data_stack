# Least privilege per layer (k8s/RUNTIME_CONTRACT.md §2), asserted on the generated policies.

mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project           = "data-stack"
  environment       = "dev"
  oidc_provider_arn = "arn:aws:iam::123456789012:oidc-provider/oidc.eks.us-east-1.amazonaws.com/id/ABC123"
  oidc_issuer       = "oidc.eks.us-east-1.amazonaws.com/id/ABC123"
  lake_bucket_arn   = "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d"
  lake_kms_key_arn  = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  lake_prefixes     = ["raw", "bronze", "silver", "gold", "quarantine", "quality", "_cdc", "_runs", "airflow-logs"]
}

run "roles_follow_the_runtime_contract" {
  command = apply

  assert {
    condition     = toset(keys(output.role_names)) == toset(["bronze-runner", "silver-runner", "gold-runner", "cdc-applier", "airflow", "metabase", "oltp-simulator"])
    error_message = "the contract's runtime roles must exist"
  }

  assert {
    condition     = alltrue([for k, n in output.role_names : n == "data-stack-dev-${k}"])
    error_message = "role names must be <project>-<env>-<service account>"
  }

  assert {
    condition     = jsondecode(output.trust_policies["bronze-runner"]).Statement[0].Condition.StringEquals["oidc.eks.us-east-1.amazonaws.com/id/ABC123:sub"] == ["system:serviceaccount:data-pipelines:bronze-runner"]
    error_message = "bronze-runner must trust only data-pipelines/bronze-runner"
  }

  assert {
    condition     = jsondecode(output.trust_policies["cdc-applier"]).Statement[0].Condition.StringEquals["oidc.eks.us-east-1.amazonaws.com/id/ABC123:sub"] == ["system:serviceaccount:cdc:cdc-applier"]
    error_message = "cdc-applier must trust only cdc/cdc-applier"
  }

  assert {
    condition = toset(jsondecode(output.trust_policies["airflow"]).Statement[0].Condition.StringEquals["oidc.eks.us-east-1.amazonaws.com/id/ABC123:sub"]) == toset([
      for sa in ["airflow-scheduler", "airflow-worker", "airflow-triggerer", "airflow-webserver", "airflow-api-server", "airflow-dag-processor"] : "system:serviceaccount:airflow:${sa}"
    ])
    error_message = "the airflow role must trust exactly the airflow chart's service accounts"
  }
}

run "bronze_runner_writes_only_raw_and_bronze" {
  command = apply

  assert {
    condition = toset(one([for s in jsondecode(output.policies["bronze-runner"]).Statement : s.Resource if s.Sid == "WriteObjects"])) == toset([
      "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/raw/*", "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/bronze/*",
    ])
    error_message = "bronze-runner may write raw/ and bronze/ only"
  }

  assert {
    condition     = one([for s in jsondecode(output.policies["bronze-runner"]).Statement : s.Resource if s.Sid == "AppendObjects"]) == ["arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/_runs/bronze/*"]
    error_message = "bronze-runner may add run records under _runs/bronze/, and not delete them"
  }

  assert {
    condition     = length(regexall("silver|gold|_cdc|quarantine|quality", output.policies["bronze-runner"])) == 0 && jsondecode(output.policies["oltp-simulator"]).Statement == []
    error_message = "bronze-runner must not reach silver, gold, quarantine, quality or _cdc; oltp-simulator gets nothing"
  }
}

run "silver_runner_reads_bronze_writes_silver_quarantine_and_quality" {
  command = apply

  assert {
    condition = toset(one([for s in jsondecode(output.policies["silver-runner"]).Statement : s.Resource if s.Sid == "WriteObjects"])) == toset([
      "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/silver/*", "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/quarantine/*",
      "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/quality/*",
    ])
    error_message = "silver-runner may write silver/, quarantine/ and quality/ only"
  }

  assert {
    condition     = one([for s in jsondecode(output.policies["silver-runner"]).Statement : s.Resource if s.Sid == "AppendObjects"]) == ["arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/_runs/silver/*"]
    error_message = "silver-runner may add run records under _runs/silver/, and not delete them"
  }

  assert {
    condition     = contains(one([for s in jsondecode(output.policies["silver-runner"]).Statement : s.Resource if s.Sid == "ReadObjects"]), "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/bronze/*")
    error_message = "silver-runner must read bronze/"
  }

  assert {
    condition     = contains(one([for s in jsondecode(output.policies["silver-runner"]).Statement : s.Resource if s.Sid == "ReadObjects"]), "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/_runs/bronze/*")
    error_message = "silver-runner must read _runs/bronze/: the task check_columns compares the columns of bronze"
  }

  assert {
    condition = !contains(flatten([for s in jsondecode(output.policies["silver-runner"]).Statement : s.Resource if s.Sid == "WriteObjects"]),
    "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/bronze/*")
    error_message = "silver-runner must not write bronze/"
  }
}

run "gold_runner_writes_gold_and_the_results_of_its_rules" {
  command = apply

  assert {
    condition     = one([for s in jsondecode(output.policies["gold-runner"]).Statement : s.Resource if s.Sid == "WriteObjects"]) == ["arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/gold/*"]
    error_message = "gold-runner may write and delete below gold/ only"
  }

  assert {
    condition     = one([for s in jsondecode(output.policies["gold-runner"]).Statement : s.Resource if s.Sid == "AppendObjects"]) == ["arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/quality/gold/*"]
    error_message = "gold-runner may add results below quality/gold/, not delete them, and not reach those of silver"
  }
}

run "cdc_applier_writes_silver_and_cdc_state" {
  command = apply

  assert {
    condition = toset(one([for s in jsondecode(output.policies["cdc-applier"]).Statement : s.Resource if s.Sid == "WriteObjects"])) == toset([
      "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/silver/*", "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/_cdc/*",
      "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/bronze/cdc/*",
    ])
    error_message = "cdc-applier may write silver/, _cdc/ and the bronze/cdc changelog only"
  }
}

run "airflow_appends_logs_without_delete" {
  command = apply

  assert {
    condition = one([for s in jsondecode(output.policies["airflow"]).Statement : s.Resource if s.Sid == "AppendObjects"]) == [
      "arn:aws:s3:::data-stack-dev-lake-1a2b3c4d/airflow-logs/*",
    ]
    error_message = "airflow may append to airflow-logs/ only"
  }

  assert {
    condition     = length(regexall("s3:DeleteObject", output.policies["airflow"])) == 0
    error_message = "airflow must not delete objects"
  }
}

run "list_and_kms_are_scoped" {
  command = apply

  assert {
    condition = toset(one([for s in jsondecode(output.policies["gold-runner"]).Statement : s.Condition.StringLike["s3:prefix"] if s.Sid == "ListOwnPrefixes"])) == toset([
      "silver", "silver/", "silver/*", "gold", "gold/", "gold/*", "quality/gold", "quality/gold/", "quality/gold/*",
    ])
    error_message = "ListBucket must be limited to the role's own prefixes"
  }

  assert {
    condition = alltrue([for k, p in output.policies : alltrue([for s in jsondecode(p).Statement :
      s.Resource == var.lake_kms_key_arn && s.Condition.StringEquals["kms:ViaService"] == "s3.us-east-1.amazonaws.com"
    if startswith(s.Sid, "Kms")])])
    error_message = "KMS permissions must be on the lake key and only via S3"
  }

  assert {
    condition     = alltrue([for p in values(output.policies) : length(regexall("\"Resource\":\"\\*\"", p)) == 0 && length(regexall("s3:\\*", p)) == 0])
    error_message = "no workload policy may use Resource \"*\" or s3:*"
  }
}

run "extra_workload_with_extra_policy" {
  command = apply

  variables {
    workloads = {
      metabase = { namespace = "bi", read = ["gold"] }
      cdc-connect = {
        namespace         = "cdc"
        extra_policy_json = "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Sid\":\"Msk\",\"Effect\":\"Allow\",\"Action\":[\"kafka-cluster:Connect\"],\"Resource\":\"arn:aws:kafka:us-east-1:123456789012:cluster/x/y\"}]}"
      }
    }
  }

  assert {
    condition     = length(jsondecode(output.policies["cdc-connect"]).Statement) == 1 && jsondecode(output.policies["cdc-connect"]).Statement[0].Sid == "Msk"
    error_message = "a workload with only extra_policy_json must get exactly those statements"
  }

  assert {
    condition     = length([for s in jsondecode(output.policies["metabase"]).Statement : s if s.Sid == "WriteObjects" || s.Sid == "KmsEncrypt"]) == 0
    error_message = "a read-only workload must not get write or encrypt permissions"
  }
}

run "rejects_unknown_prefix" {
  command = plan

  variables {
    workloads = { bronze-runner = { namespace = "data-pipelines", write = ["landing"] } }
  }

  expect_failures = [var.workloads]
}
