mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project     = "data-stack"
  environment = "dev"
  vpc_id      = "vpc-0123456789abcdef0"
  subnet_ids  = ["subnet-a", "subnet-b", "subnet-c"]
  access_entries = {
    ci-apply = { principal_arn = "arn:aws:iam::123456789012:role/data-stack-dev-gha-terraform-apply" }
    ci-plan  = { principal_arn = "arn:aws:iam::123456789012:role/data-stack-dev-gha-terraform-plan", policy = "AmazonEKSAdminViewPolicy" }
  }
}

run "cluster_is_private_encrypted_and_api_authenticated" {
  command = apply

  assert {
    condition     = aws_eks_cluster.this.name == "data-stack-dev-eks" && aws_eks_cluster.this.version == "1.34"
    error_message = "cluster name <project>-<env>-eks, default version 1.34"
  }

  assert {
    condition     = one(aws_eks_cluster.this.vpc_config).endpoint_private_access && !one(aws_eks_cluster.this.vpc_config).endpoint_public_access
    error_message = "without public CIDRs the endpoint must be private only"
  }

  assert {
    condition     = one(aws_eks_cluster.this.encryption_config).resources == toset(["secrets"]) && one(one(aws_eks_cluster.this.encryption_config).provider).key_arn == aws_kms_key.eks.arn
    error_message = "Kubernetes Secrets must be envelope-encrypted with the cluster KMS key"
  }

  assert {
    condition     = one(aws_eks_cluster.this.access_config).authentication_mode == "API" && !one(aws_eks_cluster.this.access_config).bootstrap_cluster_creator_admin_permissions
    error_message = "access entries only; the creator gets no implicit admin"
  }

  assert {
    condition     = length(aws_eks_cluster.this.enabled_cluster_log_types) == 5
    error_message = "all control-plane log types must be enabled"
  }
}

run "oidc_provider_for_irsa" {
  command = apply

  assert {
    condition     = aws_iam_openid_connect_provider.this.client_id_list == toset(["sts.amazonaws.com"])
    error_message = "the OIDC provider audience must be sts.amazonaws.com"
  }

  assert {
    condition     = output.oidc_issuer == "oidc.eks.us-east-1.amazonaws.com/id/MOCK"
    error_message = "oidc_issuer must drop https://"
  }
}

run "node_groups_spot_batch_and_hardened_nodes" {
  command = apply

  assert {
    condition     = aws_eks_node_group.this["batch"].capacity_type == "SPOT" && aws_eks_node_group.this["system"].capacity_type == "ON_DEMAND"
    error_message = "batch pool on spot, system pool on demand"
  }

  assert {
    condition     = one(aws_eks_node_group.this["batch"].taint).effect == "NO_SCHEDULE" && one(aws_eks_node_group.this["batch"].scaling_config).min_size == 0
    error_message = "batch pool tainted and able to scale to zero"
  }

  assert {
    condition     = alltrue([for lt in aws_launch_template.node : one(lt.metadata_options).http_tokens == "required" && one(lt.metadata_options).http_put_response_hop_limit == 1])
    error_message = "IMDSv2 with hop limit 1 required on every node"
  }

  assert {
    condition     = alltrue([for lt in aws_launch_template.node : one(one(lt.block_device_mappings).ebs).encrypted == "true"])
    error_message = "node volumes must be encrypted"
  }

  assert {
    condition     = !contains([for a in aws_iam_role_policy_attachment.node : a.policy_arn], "arn:aws:iam::aws:policy/AmazonEKS_CNI_Policy")
    error_message = "the CNI policy belongs to the aws-node IRSA role, not the node role"
  }
}

run "access_entries_and_addons" {
  command = apply

  assert {
    condition     = aws_eks_access_policy_association.this["ci-plan"].policy_arn == "arn:aws:eks::aws:cluster-access-policy/AmazonEKSAdminViewPolicy" && one(aws_eks_access_policy_association.this["ci-apply"].access_scope).type == "cluster"
    error_message = "access entries map to EKS access policies"
  }

  assert {
    condition     = toset(keys(aws_eks_addon.this)) == toset(["vpc-cni", "kube-proxy", "coredns", "aws-ebs-csi-driver", "eks-pod-identity-agent"])
    error_message = "core add-ons expected"
  }

  assert {
    condition     = aws_eks_addon.this["vpc-cni"].service_account_role_arn != null && aws_eks_addon.this["aws-ebs-csi-driver"].service_account_role_arn != null
    error_message = "vpc-cni and ebs-csi must use IRSA"
  }
}

run "public_endpoint_when_cidrs_given" {
  command = apply
  variables {
    endpoint_public_access_cidrs = ["203.0.113.0/24"]
  }

  assert {
    condition     = one(aws_eks_cluster.this.vpc_config).endpoint_public_access && one(aws_eks_cluster.this.vpc_config).public_access_cidrs == toset(["203.0.113.0/24"])
    error_message = "public endpoint restricted to the given CIDRs"
  }
}
