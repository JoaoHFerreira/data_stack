# Module `network`

VPC with public / private / isolated database subnets across 2-3 AZs, NAT (single or per AZ), a gateway endpoint for S3 and interface endpoints for ECR (api, dkr) and STS so image pulls and IRSA token exchange stay private, VPC flow logs, a rule-less default security group.

## Notes

- Subnet plan of a /16: public /20, private /18 (EKS pods use VPC IPs), database /22; indices are fixed so adding an AZ never renumbers.
- Database subnets have no internet route.
- EKS discovery tags only when `cluster_name` is set.

## Usage

See [`../aws_stack/main.tf`](../aws_stack/main.tf) (AWS) or [`../../envs/local/main.tf`](../../envs/local/main.tf) (local) for a real call. Tests: [`tests/`](tests) (`terraform test`, mocked providers).

<!-- BEGIN_TF_DOCS -->
## Inputs

| Name | Description | Type | Default |
|------|-------------|------|---------|
| `project` | Project name, first part of every resource name (<project>-<env>-<component>). | `string` | `required` |
| `environment` | Environment name (local, dev, prod, ...). | `string` | `required` |
| `tags` | Extra tags for every resource (merged over the module's standard tags). | `map(string)` | `{}` |
| `vpc_cidr` | IPv4 CIDR of the VPC (a /16 gives room for every subnet tier). | `string` | `10.40.0.0/16` |
| `az_count` | Number of availability zones (2-3). Subnets of each tier are spread over them. | `number` | `3` |
| `single_nat_gateway` | One NAT gateway for all AZs (cheap, dev) instead of one per AZ (resilient, prod). | `bool` | `true` |
| `cluster_name` | EKS cluster name for the subnet discovery tags (kubernetes.io/cluster/<name>). null: no cluster tags. | `string` | `null` |
| `interface_endpoints` | AWS services reached through interface VPC endpoints (private DNS), keeping image pulls and STS calls off the NAT. S3 always gets a gateway endpoint. | `list(string)` | `["ecr.api", "ecr.dkr", "sts"]` |
| `flow_logs_retention_days` | Retention of the VPC flow logs in CloudWatch; 0 disables flow logs. | `number` | `30` |
| `flow_logs_kms_key_arn` | Optional KMS key for the flow log group (needs a key policy for logs.<region>.amazonaws.com). | `string` | `null` |

## Outputs

| Name | Description |
|------|-------------|
| `vpc_id` | ID of the VPC. |
| `vpc_cidr` | CIDR of the VPC. |
| `azs` | Availability zones in use. |
| `public_subnet_ids` | Public subnets (load balancers, NAT). |
| `private_subnet_ids` | Private subnets (EKS nodes and pods, interface endpoints, MSK). |
| `database_subnet_ids` | Isolated subnets without internet route (RDS). |
| `private_route_table_ids` | Route tables of the private subnets. |
| `nat_gateway_count` | Number of NAT gateways. |
| `interface_endpoint_ids` | Interface endpoint ID per service. |
<!-- END_TF_DOCS -->
