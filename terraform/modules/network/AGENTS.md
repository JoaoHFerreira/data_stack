# AGENTS.md: terraform/modules/network

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The plan of a /16: public /20, private /18 (pods use addresses of the VPC), database /22. The index of each subnet
  is fixed, so another zone never renumbers one. `vpc_cidr` may not be smaller than a /18.
- The database subnets have no route to the internet, and nothing may use the default security group.
- The tags by which EKS finds its subnets are set only with `cluster_name`.

## Gotchas

- Another interface endpoint costs money per zone and hour. S3 has a gateway endpoint, which is free.
- Changing `single_nat_gateway` changes the address from which the stack reaches the internet.
