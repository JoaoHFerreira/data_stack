# AGENTS.md: terraform/modules/aws_stack

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- `stack_keys.json` lists the keys that the variable `stack` of `envs/aws-dev` and `aws-prod` takes; any other key is
  refused there. See [../../envs/AGENTS.md](../../envs/AGENTS.md#invariants), invariant 2.
- `workloads` is written out here, so the default of [iam_workloads](../iam_workloads) is not what AWS gets. A right
  that a runtime role gains or loses goes into both; the tests of `iam_workloads` see only their own.
- The very first apply has `enable_platform = false`: the helm and kubernetes providers need a cluster to connect to.
- MinIO is never installed (`minio = false` is merged last).

## Gotchas

- `deletion_protection` decides more than its name says: with `false`, `destroy` also deletes a lake and image
  repositories that are not empty, and secrets are gone at once instead of after 30 days.
- `db_multi_az` replaces the `multi_az` of each entry of `db_instances`, and `db_instance_class` the class of all but
  `platform`.
- Only generated secrets are copied into the cluster: `k8s_secrets` would fail on an empty placeholder.
- The names of the two CI roles that get access to the cluster are written here; `github_oidc` makes the roles.
- `rotation` of `secrets` and `revision` of `k8s_secrets` are not variables of this module or of `stack`: a rotation
  needs a change of the code.
