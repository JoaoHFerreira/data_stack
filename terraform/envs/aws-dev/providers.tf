provider "aws" {
  region = var.region

  default_tags {
    tags = merge(var.tags, {
      Project     = var.project
      Environment = var.environment
      ManagedBy   = "terraform"
    })
  }
}

# Short-lived token, never stored (ephemeral). The cluster name is static, so this works
# before the cluster exists.
ephemeral "aws_eks_cluster_auth" "this" {
  name = "${var.project}-${var.environment}-eks"
}

provider "kubernetes" {
  host                   = module.stack.cluster_endpoint
  cluster_ca_certificate = base64decode(module.stack.cluster_ca_certificate)
  token                  = ephemeral.aws_eks_cluster_auth.this.token
}

provider "helm" {
  kubernetes = {
    host                   = module.stack.cluster_endpoint
    cluster_ca_certificate = base64decode(module.stack.cluster_ca_certificate)
    token                  = ephemeral.aws_eks_cluster_auth.this.token
  }
}
