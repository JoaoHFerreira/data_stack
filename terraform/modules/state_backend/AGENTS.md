# AGENTS.md: terraform/modules/state_backend

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- The key of a state is `<env>/terraform.tfstate`: the CI roles may read and write only below `<env>/`.
- The bucket has `prevent_destroy`, so `destroy` fails on purpose. Its old versions are the backup of the state.

## Gotchas

- The end of the bucket's name is calculated from the account and the region. Copy it from the outputs of
  `envs/bootstrap`.
