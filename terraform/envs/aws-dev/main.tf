module "stack" {
  source = "../../modules/aws_stack"

  project     = var.project
  environment = var.environment
  tags        = var.tags

  vpc_cidr                     = lookup(var.stack, "vpc_cidr", "10.40.0.0/16")
  az_count                     = lookup(var.stack, "az_count", 3)
  single_nat_gateway           = lookup(var.stack, "single_nat_gateway", true)
  kubernetes_version           = lookup(var.stack, "kubernetes_version", "1.34")
  node_groups                  = lookup(var.stack, "node_groups", null)
  db_multi_az                  = lookup(var.stack, "db_multi_az", false)
  db_instance_class            = lookup(var.stack, "db_instance_class", null)
  deletion_protection          = lookup(var.stack, "deletion_protection", false)
  kafka_mode                   = lookup(var.stack, "kafka_mode", "strimzi")
  releases                     = lookup(var.stack, "releases", {})
  release_overrides            = lookup(var.stack, "release_overrides", {})
  endpoint_public_access_cidrs = var.endpoint_public_access_cidrs
  cluster_admin_arns           = var.cluster_admin_arns
  image_tag                    = var.image_tag
  image_tags                   = var.image_tags
  enable_platform              = var.enable_platform
}
