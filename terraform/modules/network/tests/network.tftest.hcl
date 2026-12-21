mock_provider "aws" {
  source = "../../tests/mocks/aws"
}

variables {
  project      = "data-stack"
  environment  = "dev"
  cluster_name = "data-stack-dev-eks"
}

run "three_tiers_across_azs" {
  command = apply

  assert {
    condition     = length(aws_subnet.public) == 3 && length(aws_subnet.private) == 3 && length(aws_subnet.database) == 3
    error_message = "one subnet per tier per AZ expected"
  }

  assert {
    condition     = length(distinct(aws_subnet.private[*].availability_zone)) == 3
    error_message = "private subnets must be in distinct AZs"
  }

  assert {
    condition     = aws_subnet.private[0].cidr_block == "10.40.64.0/18" && aws_subnet.public[0].cidr_block == "10.40.0.0/20" && aws_subnet.database[0].cidr_block == "10.40.48.0/22"
    error_message = "unexpected subnet plan"
  }

  assert {
    condition     = alltrue([for s in aws_subnet.public : !s.map_public_ip_on_launch])
    error_message = "public subnets must not auto-assign public IPs"
  }

  assert {
    condition     = alltrue([for s in aws_subnet.private : s.tags["kubernetes.io/role/internal-elb"] == "1" && s.tags["kubernetes.io/cluster/data-stack-dev-eks"] == "shared"])
    error_message = "private subnets need the EKS discovery tags"
  }

  assert {
    condition     = aws_vpc.this.tags["Name"] == "data-stack-dev-vpc" && aws_vpc.this.tags["ManagedBy"] == "terraform"
    error_message = "VPC naming/tags"
  }
}

run "single_nat_by_default_one_per_az_in_prod" {
  command = apply

  assert {
    condition     = length(aws_nat_gateway.this) == 1
    error_message = "dev default: one NAT gateway"
  }
}

run "nat_per_az" {
  command = apply
  variables {
    single_nat_gateway = false
  }

  assert {
    condition     = length(aws_nat_gateway.this) == 3 && length(distinct(aws_route.private_nat[*].nat_gateway_id)) == 3
    error_message = "one NAT per AZ, each private route table uses its own"
  }
}

run "private_endpoints_for_s3_ecr_sts" {
  command = apply

  assert {
    condition     = aws_vpc_endpoint.s3.vpc_endpoint_type == "Gateway" && aws_vpc_endpoint.s3.service_name == "com.amazonaws.us-east-1.s3"
    error_message = "S3 must use a gateway endpoint"
  }

  assert {
    condition     = toset(keys(aws_vpc_endpoint.interface)) == toset(["ecr.api", "ecr.dkr", "sts"]) && alltrue([for e in aws_vpc_endpoint.interface : e.private_dns_enabled])
    error_message = "ECR and STS interface endpoints with private DNS expected"
  }

  assert {
    condition     = aws_vpc_security_group_ingress_rule.endpoints_https.cidr_ipv4 == "10.40.0.0/16" && aws_vpc_security_group_ingress_rule.endpoints_https.from_port == 443
    error_message = "endpoints accept only HTTPS from the VPC"
  }

  assert {
    condition     = length(aws_default_security_group.this.ingress) == 0 && length(aws_default_security_group.this.egress) == 0
    error_message = "the default security group must have no rules"
  }
}

run "database_subnets_are_isolated" {
  command = apply

  assert {
    condition     = length(aws_route_table.database.route) == 0
    error_message = "database route table must have no internet route"
  }

  assert {
    condition     = length(aws_flow_log.this) == 1 && aws_flow_log.this[0].traffic_type == "ALL"
    error_message = "flow logs must capture all traffic"
  }
}

run "rejects_small_vpc" {
  command = plan
  variables {
    vpc_cidr = "10.0.0.0/24"
  }
  expect_failures = [var.vpc_cidr]
}
