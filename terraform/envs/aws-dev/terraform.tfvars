# Development: cheap and disposable.
environment = "dev"
region      = "us-east-1"

# GitHub-hosted runners apply the charts through the public endpoint (IAM-authenticated).
# Narrow this to your runners / VPN egress when possible.
endpoint_public_access_cidrs = ["0.0.0.0/0"]

stack = {
  single_nat_gateway  = true
  az_count            = 2
  deletion_protection = false
  kafka_mode          = "strimzi"
  db_multi_az         = false
  node_groups = {
    system = { instance_types = ["t3.large"], min_size = 1, max_size = 3, desired_size = 2, labels = { "data-stack.io/pool" = "system" } }
    batch = {
      instance_types = ["m7i.large", "m6i.large", "m6a.large"], capacity_type = "SPOT", min_size = 0, max_size = 4, desired_size = 0
      labels         = { "data-stack.io/pool" = "batch" }
      taints         = [{ key = "data-stack.io/pool", value = "batch", effect = "NO_SCHEDULE" }]
    }
  }
}
