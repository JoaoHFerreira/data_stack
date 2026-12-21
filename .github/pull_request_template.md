## What and why

<!-- One paragraph: the change and the reason. Link the issue: Closes #123 -->

## Components touched

<!-- CI runs only the affected components (ci/components.toml); list them. -->

- [ ] `make lint test-unit` pass locally for each touched component
- [ ] `make test-integration` passes (or CI ran it) when behaviour changed
- [ ] README.md / AGENTS.md updated (contract: every component documents itself)
- [ ] Contract or runtime-contract change? Updated `docs/component-contract.md` / `k8s/RUNTIME_CONTRACT.md` and every consumer in this PR
- [ ] Infra change? Read the `terraform plan` comment on this PR

## Release / deploy notes

<!-- New image version? Tag `<component>/vX.Y.Z` after merge (bump the version file in this PR). -->
