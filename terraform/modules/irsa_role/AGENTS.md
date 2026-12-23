# AGENTS.md: terraform/modules/irsa_role

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The trust names each service account in full. A wildcard is refused, and so is an issuer with `https://`: the
  condition would never match, and the pod would get "not authorized" with a role that looks right.

## Gotchas

- `attach_policy` must be known at plan time, also when the policy itself is not: `count` depends on it.
- With `attach_policy = false` a policy that is given is left out, and Terraform reports nothing.
