# scripts/: developer scripts

Two scripts for working on the repository. CI's own scripts are in [ci/scripts](../ci/scripts).

## dev-services.sh

PostgreSQL, MySQL and Docker for the integration tests, with the databases installed on the
machine itself (Ubuntu 24.04). Use it on a development or cloud machine you can change; elsewhere
use [ci/scripts/test-services.sh](../ci/scripts/test-services.sh), which runs them in containers.

```bash
scripts/dev-services.sh setup    # once, as root: install, configure and start
scripts/dev-services.sh up       # start what is not running (the default)
scripts/dev-services.sh status
```

`setup` does not install Docker: without it the databases work, and the script says what will not run. The log of a
Docker daemon that it starts is `/tmp/dockerd.log`.

## checkpoint.sh

Snapshots of the working tree, tracked and untracked files, without touching the branch. Use it
during long work, to get files back after a bad edit.

```bash
scripts/checkpoint.sh save "before the refactor"
scripts/checkpoint.sh list
scripts/checkpoint.sh show [ref]       # which files differ from HEAD
scripts/checkpoint.sh restore [ref]    # overwrite files with the checkpoint's (default: latest)
scripts/checkpoint.sh loop [minutes]   # save repeatedly
```

Checkpoints are local Git refs: they are lost with the clone unless pushed (see the header of the
script). `save` does nothing when no file changed since the last one, and keeps the newest 50
(`CHECKPOINT_KEEP`). It works in the main checkout and in a linked worktree (`git worktree`).
