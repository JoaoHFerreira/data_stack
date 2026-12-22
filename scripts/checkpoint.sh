#!/usr/bin/env bash
# Snapshot the whole working tree (tracked + untracked, honouring .gitignore) into
# refs/checkpoints/* without touching the branch, the index or any file.
#
#   scripts/checkpoint.sh [save] [message]   save a checkpoint (skipped if nothing changed)
#   scripts/checkpoint.sh list               list checkpoints, newest first
#   scripts/checkpoint.sh show [ref]         files that differ from HEAD in a checkpoint
#   scripts/checkpoint.sh restore [ref]      write a checkpoint's files back into the tree
#   scripts/checkpoint.sh loop [minutes]     save every N minutes (default 10)
#
# Checkpoints live only in this clone. Push them to keep them off-machine:
#   git push origin 'refs/checkpoints/*:refs/checkpoints/*'
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
KEEP=${CHECKPOINT_KEEP:-50}

save() {
  local msg=${1:-checkpoint} index src tree parent commit stamp
  index=$(mktemp)
  trap 'rm -f "$index"' RETURN
  # In a linked worktree .git is a file and the index lives under the worktree's own git dir.
  # Without an index, the temporary one stays absent: git then starts an empty index.
  src=$(git rev-parse --git-path index)
  if [ -f "$src" ]; then cp "$src" "$index"; else rm -f "$index"; fi
  GIT_INDEX_FILE=$index git add -A
  tree=$(GIT_INDEX_FILE=$index git write-tree)
  if parent=$(git rev-parse -q --verify refs/checkpoints/latest) &&
     [ "$(git rev-parse "$parent^{tree}")" = "$tree" ]; then
    echo "no changes since $(git log -1 --format=%cd --date=iso "$parent")"
    return 0
  fi
  commit=$(git commit-tree "$tree" -p HEAD -m "checkpoint: $msg")
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  git update-ref "refs/checkpoints/$stamp" "$commit"
  git update-ref refs/checkpoints/latest "$commit"
  git for-each-ref --sort=-refname --format='%(refname)' 'refs/checkpoints/2*' |
    tail -n +"$((KEEP + 1))" | xargs -r -n1 git update-ref -d
  echo "saved refs/checkpoints/$stamp ($commit)"
}

case ${1:-save} in
  save) shift || true; save "${*:-checkpoint}" ;;
  list) git for-each-ref --sort=-refname --format='%(refname:short)  %(objectname:short)  %(contents:subject)' refs/checkpoints ;;
  show) git diff --stat HEAD "${2:-refs/checkpoints/latest}" ;;
  restore) git checkout "${2:-refs/checkpoints/latest}" -- . && echo "restored ${2:-latest} into the working tree (index updated; review with git status)" ;;
  loop) while true; do save "auto" || true; sleep $(( ${2:-10} * 60 )); done ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
