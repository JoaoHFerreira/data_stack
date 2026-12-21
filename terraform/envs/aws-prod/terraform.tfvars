# Production: same modules as dev; resilient and protected.
environment = "prod"
region      = "us-east-1"

# Private API endpoint by default: run the platform apply from a runner inside the VPC, or
# list the runners' egress CIDRs here.
endpoint_public_access_cidrs = []

stack = {
  vpc_cidr            = "10.50.0.0/16"
  az_count            = 3
  single_nat_gateway  = false # one NAT per AZ
  deletion_protection = true  # EKS + RDS protection, final snapshots, no force-destroy
  db_multi_az         = true
  db_instance_class   = "db.m7g.large"
  kafka_mode          = "strimzi" # or msk_serverless / msk_provisioned
  node_groups = {
    system = { instance_types = ["m7i.xlarge", "m6i.xlarge"], min_size = 3, max_size = 6, desired_size = 3, labels = { "data-stack.io/pool" = "system" } }
    batch = {
      instance_types = ["m7i.2xlarge", "m6i.2xlarge", "m7a.2xlarge", "r7i.2xlarge"], capacity_type = "SPOT", min_size = 0, max_size = 20, desired_size = 0, disk_size_gb = 100
      labels         = { "data-stack.io/pool" = "batch" }
      taints         = [{ key = "data-stack.io/pool", value = "batch", effect = "NO_SCHEDULE" }]
    }
  }
}
