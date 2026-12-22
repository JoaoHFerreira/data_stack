# AGENTS.md: scripts/

Instructions for AI coding agents. Human docs: [README.md](README.md).

## Invariants

- The services and logins of `dev-services.sh` follow
  [docs/component-contract.md](../docs/component-contract.md), as
  [ci/scripts/test-services.sh](../ci/scripts/test-services.sh) does: change them together.
- `checkpoint.sh save` must not touch the branch, the index or any file.

## Gotchas

- The services are shared by every session on the machine. `setup` restarts both databases, and
  `up` replaces a Docker daemon that does not answer. Let one agent manage them.
- `checkpoint.sh save` fails in a linked worktree with `index file smaller than expected`: it
  copies `.git/index`, and there `.git` is a file.
- Checkpoint refs, `latest` included, are shared by all worktrees of a clone: `restore` without a
  ref may bring back another tree's files.
- `restore` overwrites uncommitted changes, stages what it restores, and keeps files created
  after the checkpoint.
- Untracked files that `.gitignore` does not cover end up in a checkpoint: check before pushing
  one, so no secret leaves the machine.

## Checking a change

`make -C ci lint` does not cover this folder and nothing tests it. Run
`shellcheck scripts/*.sh` (`make -C ci tools` installs it in `ci/.bin`), and try `checkpoint.sh`
in a scratch repository.

## Also check

[AGENTS.md](../AGENTS.md#starting-in-a-cloud-session) and the root [Makefile](../Makefile)
(`dev-services`, `checkpoint`), which call these scripts.
