# AGENTS.md: terraform/modules/eks

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The policy of the VPC CNI is on the role of `aws-node` (IRSA), never on the role of the nodes. With the hop limit 1 of
  IMDSv2, a pod cannot reach the credentials of its node.
- The API endpoint is public only when `endpoint_public_access_cidrs` is not empty, and then only for those addresses.
- `access_entries` is the only way in: there is no `aws-auth`, and whoever creates the cluster gets no rights by itself.
- `desired_size` is ignored after the creation. Change `min_size` to get more nodes.

## Gotchas

- **Nothing scales the nodes.** The role for `kube-system/cluster-autoscaler` and the tags it needs exist, but no
  chart and no Terraform file installs the autoscaler.
- **Nothing runs on the group `batch`.** It has the taint `data-stack.io/pool=batch:NoSchedule`, and no chart and no
  pipeline has a toleration for it. It starts with 0 nodes, so the processors run on `system`.
- Add-ons wait for the node groups: coredns and the EBS driver are not active without a node. An update keeps what
  somebody changed in the cluster (`PRESERVE`).
