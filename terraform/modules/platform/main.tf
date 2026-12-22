locals {
  charts = coalesce(var.charts_dir, "${path.module}/../../../k8s/charts")
  t      = var.target
  aws    = var.target == "aws"

  on = {
    minio          = !local.aws && var.releases.minio
    oltp_simulator = var.releases.oltp_simulator
    kafka          = var.releases.kafka
    cdc_applier    = var.releases.cdc_applier
    airflow        = var.releases.airflow
    trino          = !local.aws && var.releases.trino
    metabase       = var.releases.metabase
    observability  = var.releases.observability
  }

  global = merge(
    { environment = var.environment },
    var.image_registry == "" ? {} : { imageRegistry = var.image_registry },
  )
  # Per-image tag: image_tags[<image>] wins over image_tag; null means the chart's appVersion.
  tags = {
    for name in ["oltp-simulator", "cdc-applier", "cdc-connect-strimzi"] :
    name => lookup(var.image_tags, name, var.image_tag)
  }
  image_values = {
    for name, tag in local.tags : name => tag == null ? {} : { image = { tag = tag } }
  }

  # The applier job specs name the local bucket (s3://lake/...) and the in-cluster Kafka:
  # rewrite them for this environment (k8s asked Terraform to override the bucket names).
  applier_jobs_src = yamldecode(file("${local.charts}/cdc-applier/values.yaml")).jobs
  applier_jobs = jsondecode(replace(
    replace(jsonencode(local.applier_jobs_src), "s3://lake/", "s3://${var.lake.bucket}/"),
    "cdc-kafka-bootstrap.cdc.svc.cluster.local:9092",
    var.kafka == null ? "cdc-kafka-bootstrap.cdc.svc.cluster.local:9092" : var.kafka.bootstrap_servers,
  ))

  airflow_irsa = lookup(var.role_arns, "airflow", "")
  airflow_sa = { for c, sa in {
    webserver = "airflow-webserver", scheduler = "airflow-scheduler", workers = "airflow-worker", triggerer = "airflow-triggerer"
    } : c => { serviceAccount = { create = true, name = sa, annotations = local.airflow_irsa == "" ? {} : {
      "eks.amazonaws.com/role-arn"               = local.airflow_irsa
      "eks.amazonaws.com/sts-regional-endpoints" = "true"
  } } } }

  computed = {
    runtime = {
      global = { environment = var.environment }
      lake = merge(
        { bucket = var.lake.bucket, region = var.lake.region, allowHttp = var.lake.allow_http, urlStyle = var.lake.url_style },
        var.lake.endpoint == "" ? {} : { endpoint = var.lake.endpoint },
      )
      serviceAccounts = { for k in ["bronze-runner", "silver-runner", "gold-runner", "cdc-applier", "oltp-simulator", "metabase"] : k => { roleArn = lookup(var.role_arns, k, "") } }
    }
    minio = { global = { environment = var.environment } }
    oltp = merge({ global = local.global }, local.image_values["oltp-simulator"], var.databases == null ? {} : {
      postgres = { enabled = false, external = { host = var.databases.commerce_host } }
      mysql    = { enabled = false, external = { host = var.databases.operations_host } }
    })
    kafka = merge({ global = local.global }, var.kafka == null ? {} : {
      external = { enabled = true, bootstrapServers = var.kafka.bootstrap_servers, securityProtocol = var.kafka.security_protocol }
      }, {
      connect = merge({ metrics = { enabled = local.on.observability } }, var.image_registry == "" ? {} : {
        image = "${var.image_registry}/cdc-connect-strimzi:${coalesce(local.tags["cdc-connect-strimzi"], "latest")}"
      })
    })
    cdc-applier = merge(
      { global = local.global, jobs = local.applier_jobs, metrics = { enabled = local.on.observability } },
      local.image_values["cdc-applier"],
    )
    airflow = {
      global  = { environment = var.environment }
      runtime = { imageRegistry = var.image_registry, lake = { bucket = var.lake.bucket, region = var.lake.region } }
      airflow = local.airflow_sa
    }
    trino    = { global = { environment = var.environment } }
    # The dashboards read gold through Trino.
    metabase = { global = { environment = var.environment }, gold = { enabled = local.on.trino } }
    # Alerts only for what is installed: an alert on an absent component would fire for ever.
    observability = {
      global    = { environment = var.environment }
      pipelines = { enabled = local.on.airflow }
      cdc = {
        enabled     = local.on.kafka && local.on.cdc_applier
        applierJobs = [for name, job in local.applier_jobs : name if job.continuous]
      }
    }
  }

  values = { for k, v in local.computed : k => [
    file("${local.charts}/${local.chart_dirs[k]}/values-${local.t}.yaml"),
    yamlencode(v),
    # not lookup(): its default must have the same type as the other elements, so {} never does
    yamlencode(contains(keys(var.release_overrides), k) ? var.release_overrides[k] : null),
  ] }

  chart_dirs = {
    runtime     = "pipeline-runtime", minio = "minio", oltp = "oltp-simulator", kafka = "kafka",
    cdc-applier = "cdc-applier", airflow = "airflow", trino = "trino", metabase = "metabase", observability = "observability"
  }
}

# 1. Namespaces, service accounts (IRSA), RBAC, lake-config. Release name and namespace per
#    k8s/README.md (Install order).
resource "helm_release" "runtime" {
  name      = "runtime"
  chart     = "${local.charts}/pipeline-runtime"
  namespace = "default"
  values    = local.values.runtime
  wait      = var.wait
  timeout   = var.timeout_seconds
}

resource "helm_release" "minio" {
  count = local.on.minio ? 1 : 0

  name      = "minio"
  chart     = "${local.charts}/minio"
  namespace = "lake"
  values    = local.values.minio
  wait      = var.wait
  timeout   = var.timeout_seconds

  depends_on = [helm_release.runtime]
}

resource "helm_release" "oltp" {
  count = local.on.oltp_simulator ? 1 : 0

  name      = "oltp"
  chart     = "${local.charts}/oltp-simulator"
  namespace = "sources"
  values    = local.values.oltp
  wait      = false # hook Jobs (bootstrap, seed) are the readiness gate
  # Referencing secrets_ready orders this release after the db-* Secrets (k8s_secrets module).
  description = "oltp-simulator; secrets ${var.secrets_ready}"
  timeout     = var.timeout_seconds

  depends_on = [helm_release.runtime, helm_release.minio]
}

resource "helm_release" "kafka" {
  count = local.on.kafka ? 1 : 0

  name        = "kafka"
  chart       = "${local.charts}/kafka"
  namespace   = "cdc"
  values      = local.values.kafka
  description = "kafka; secrets ${var.secrets_ready}"
  wait        = var.wait
  timeout     = var.timeout_seconds

  depends_on = [helm_release.oltp]
}

resource "helm_release" "cdc_applier" {
  count = local.on.cdc_applier ? 1 : 0

  name      = "cdc-applier"
  chart     = "${local.charts}/cdc-applier"
  namespace = "cdc"
  values    = local.values["cdc-applier"]
  wait      = var.wait
  timeout   = var.timeout_seconds

  depends_on = [helm_release.kafka]
}

resource "helm_release" "airflow" {
  count = local.on.airflow ? 1 : 0

  name        = "airflow" # service names depend on it
  chart       = "${local.charts}/airflow"
  namespace   = "airflow"
  values      = local.values.airflow
  description = "airflow; secrets ${var.secrets_ready}"
  wait        = var.wait
  timeout     = var.timeout_seconds

  depends_on = [helm_release.cdc_applier, helm_release.runtime]
}

# On a laptop only: its post-install Job registers the gold tables, and needs lake-config and the lake.
resource "helm_release" "trino" {
  count = local.on.trino ? 1 : 0

  name      = "trino"
  chart     = "${local.charts}/trino"
  namespace = "bi"
  values    = local.values.trino
  wait      = var.wait
  timeout   = var.timeout_seconds

  depends_on = [helm_release.runtime, helm_release.minio]
}

resource "helm_release" "metabase" {
  count = local.on.metabase ? 1 : 0

  name        = "metabase"
  chart       = "${local.charts}/metabase"
  namespace   = "bi"
  values      = local.values.metabase
  description = "metabase; secrets ${var.secrets_ready}"
  wait        = var.wait
  timeout     = var.timeout_seconds

  depends_on = [helm_release.airflow, helm_release.trino, helm_release.runtime]
}

# Last: its exporters read Secrets of the airflow and cdc namespaces.
resource "helm_release" "observability" {
  count = local.on.observability ? 1 : 0

  name        = "observability"
  chart       = "${local.charts}/observability"
  namespace   = "observability"
  values      = local.values.observability
  description = "observability; secrets ${var.secrets_ready}"
  wait        = var.wait
  timeout     = var.timeout_seconds

  depends_on = [helm_release.airflow, helm_release.cdc_applier, helm_release.runtime]
}
