<!-- One open point per PR. Rule: AGENTS.md, "Pull requests". -->

## What

<!-- What changes, in one short paragraph or a few bullets. Name the components (ci/components.toml). -->

## Why

<!-- The problem or decision behind it, and the alternatives you rejected. -->

## Reference docs

<!-- Links to what a reviewer needs: repo docs changed or relied on (AGENTS.md, specs, contracts,
     the docs/CHECKLIST.md row) and external docs. Write "none" with a reason if there are none. -->

## Checks

<!-- Commands run and their numbers. Say what was not run and why. -->

- [ ] `make -C <component> lint test-unit` pass for each touched component
- [ ] `make -C <component> test-integration` passes, or CI runs it, when behaviour changed
- [ ] The AGENTS.md of each touched component records the change; README.md too if behaviour changed
- [ ] Contract change? The spec / `k8s/RUNTIME_CONTRACT.md` and every consumer change in this PR
- [ ] Infra change? Read the `terraform plan` comment on this PR

## Release / deploy notes

<!-- New image version, manual step, or "none". -->
