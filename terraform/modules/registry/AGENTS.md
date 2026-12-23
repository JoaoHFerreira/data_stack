# AGENTS.md: terraform/modules/registry

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- Tags are immutable: a tag always means the same image, and a deployment to prod copies it by digest.
- `images` is the list of `ci/components.toml` and of RUNTIME_CONTRACT.md §8 (`make -C ci test-unit` compares them).

## Gotchas

- Only the newest images are kept (`keep_tagged_images`), whether they run or not. A rollback to an older one
  needs a new push.
- `force_delete` is for dev: with it, `destroy` deletes repositories that still have images.
