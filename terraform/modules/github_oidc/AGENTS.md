# AGENTS.md: terraform/modules/github_oidc

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The trust names `aud` and `sub`: the repository, with a ref or an environment. No wildcard for the repository.
- `apply` trusts only the GitHub Environment. `plan` also trusts pull requests, so it reads and never writes, except
  for the lock of the state.
- `apply` is denied every change of a role `<project>-*-gha-*`: only [envs/bootstrap](../../envs/README.md) changes
  the CI roles, or a pull request could give itself rights.
- Each role reads and writes state only below `<env>/`.
- The names of the roles are used by [.github/workflows](../../../.github/workflows) and by `aws_stack`.

## Gotchas

- `plan` can read the values of the secrets of its environment and the master passwords that RDS keeps, because the
  module `k8s_secrets` reads them during a plan.
- An AWS account has one provider for GitHub. `envs/bootstrap` calls this module twice: the first environment makes
  the provider, the others get its ARN.
- `iam:*` of `apply` covers names with the prefix of the environment. A role with another name fails at apply, not at
  plan.
