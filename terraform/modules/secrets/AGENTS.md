# AGENTS.md: terraform/modules/secrets

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- Values are made as ephemeral passwords and written through write-only attributes: never in a plan or in the state.
- The names are `<project>/<env>/<name of the Kubernetes Secret>`, by which `github_oidc` limits who reads them.
- Passwords contain only characters that are safe in a URL, because they end up in connection strings.

## Gotchas

- To rotate: raise `rotation` here **and** `revision` in [k8s_secrets](../k8s_secrets), then upgrade the release
  `oltp`, whose `db-bootstrap` Jobs give the users of the databases the new passwords. With only the first, the
  cluster keeps the old ones.
- `db-*-catalog-reader`, which the portal can use, is not made here.
- A deleted secret keeps its name for `recovery_window_days`: creating it again before that fails.
