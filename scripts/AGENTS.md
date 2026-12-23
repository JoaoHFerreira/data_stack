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
- `setup` and `up` hold a lock (`/tmp/data-stack-dev-services.lock`): two starts would delete each other's Docker
  socket. A server started by the script gets `9>&-`, or it would keep the lock until it stops.
- MySQL ignores a configuration file that everyone may write, with only a warning. `setup` therefore sets the mode of
  its files, and reads the settings back from both servers before it says that it worked.
- In a linked worktree `.git` is a file: `checkpoint.sh save` finds the index with
  `git rev-parse --git-path index` (covered by `ci/tests/test_checkpoint.py`).
- Checkpoint refs, `latest` included, are shared by all worktrees of a clone: `restore` without a
  ref may bring back another tree's files.
- `restore` overwrites uncommitted changes, stages what it restores, and keeps files created
  after the checkpoint.
- Untracked files that `.gitignore` does not cover end up in a checkpoint: check before pushing
  one, so no secret leaves the machine.

## Checking a change

`make -C ci lint` runs ShellCheck on this folder (`ci/components.toml` lists it in the `ci`
component), and `make -C ci test-unit` saves a checkpoint from a linked worktree of a scratch
repository. Try `checkpoint.sh` in a scratch repository after a change.

## Also check

[AGENTS.md](../AGENTS.md#starting-in-a-cloud-session) and the root [Makefile](../Makefile)
(`dev-services`, `checkpoint`), which call these scripts.
