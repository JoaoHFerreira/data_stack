# AGENTS.md: terraform/envs/

Instructions for AI coding agents. Human docs: [README.md](README.md). Conventions and module
invariants: [../AGENTS.md](../AGENTS.md).

**Never run `terraform apply`, `destroy`, `import`, `state` or `force-unlock` against AWS unless
the user asked for that exact action on that environment.** Editing files here is not harmless
either: merging to `main` applies `aws-dev` automatically once the account is configured.

## Commands (mock providers: no credentials, nothing reaches a cloud)

```bash
make -C terraform tools            # pinned tools into terraform/.bin
make -C terraform lint             # includes validate of every env and the aws-dev/aws-prod diff
make -C terraform test-unit        # terraform test in every module and env
cd terraform/envs/aws-prod && terraform init -backend=false && terraform test   # one env
```

Registry blocked: see [../AGENTS.md](../AGENTS.md#commands) for the provider mirror.
`make -C terraform test-integration` really applies and destroys `local` (Docker, kind).

## Invariants

1. A change to a `.tf` file of `aws-dev` goes into `aws-prod` in the same change. Settings that
   differ belong in `terraform.tfvars`.
2. A new setting inside `stack` needs a module variable, its `lookup()` line in both `main.tf` files,
   its name in [stack_keys.json](../modules/aws_stack/stack_keys.json) and a value in the run
   `every_stack_key_is_accepted` of both env tests. `var.stack` refuses a key that is not in the
   list, and the env tests fail if the list and the `lookup()` lines differ. Keep the check on the
   keys: an `object` type drops unknown attributes without an error.
3. The backend key stays `<env>/terraform.tfstate`: the CI roles can only write below `<env>/`.
4. `bootstrap` creates the roles CI runs with. Changing role names or trust affects
   [.github/workflows](../../.github/workflows) and needs a manual apply by an administrator.
5. `backend.hcl`, state and plan files are never committed. Name a plan file `*.tfplan`; a file
   called just `tfplan` is not ignored by Git.

## Gotchas

- The env tests of `aws-dev` and `aws-prod` check the cluster name and the keys of `stack`, not the
  values. A dangerous `terraform.tfvars` change passes `test-unit`: review the values themselves.
- With `deletion_protection = true`, database changes wait for the maintenance window
  (`apply_immediately` is off).
- `local` points its Helm provider at the cluster it creates and, unless `kubeconfig_path` is
  set, merges that cluster into your kubeconfig.

## Also check

[modules/aws_stack](../modules/aws_stack) and [modules/platform](../modules/platform),
[RUNTIME_CONTRACT.md](../../k8s/RUNTIME_CONTRACT.md),
[_terraform.yml](../../.github/workflows/_terraform.yml) and
[terraform-env.sh](../../ci/scripts/terraform-env.sh).
