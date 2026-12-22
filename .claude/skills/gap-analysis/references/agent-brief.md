# Shared brief for the gap tasks (JoaoHFerreira/data_stack)

The repository owner asked for <number> gaps of docs/GAPS.md to be fixed in parallel, each in its own
branch. This replaces the "at most two tasks at a time" rule for this run only. All other rules
in AGENTS.md hold.

## Set up
1. You are in your own git worktree. Check with `git rev-parse --show-toplevel`: it must NOT be
   <main checkout>. If it is, stop and report. Never edit files in <main checkout>.
2. `git switch -c <your branch> origin/main` before any edit.
3. Read AGENTS.md, your section of docs/GAPS.md, and the README.md and AGENTS.md of each
   component you touch. GAPS.md is evidence, not truth: confirm the problem yourself first, and
   say so if it is wrong.

## Stay in your lane
- Change only what your gap needs. Other agents work at the same time in other worktrees.
- Do NOT edit docs/GAPS.md or docs/CHECKLIST.md: every branch would conflict there. Instead put in
  your report the exact text you propose for your CHECKLIST row(s). The coordinator adds it.
- Do update the AGENTS.md (and README.md if behaviour changed) of components you touch.
- <Open pull requests that touch the same files, or delete this point>. Do not build on them, but keep
  compatible: after committing, run `git merge-tree --write-tree --name-only HEAD origin/<branch>`
  and report conflicts other than docs/CHECKLIST.md.
- Something else broken? Report it, do not fix it.

## Shared machine: <cores, memory, free disk>
- PostgreSQL, MySQL and Docker are already running. Do not run scripts/dev-services.sh, do not
  restart or stop services, do not prune Docker. Only stop processes you started.
- Only the <id> task uses PostgreSQL/MySQL. Only the <id> task may build images or compile Rust/Spark.
- Run only the tests of the components you touch, not the whole repository. Keep virtual
  environments and build targets out of Git. Temporary files go in a folder of your own below
  <scratchpad>/<your gap id>/.
- The network allows package registries and GitHub, not every site. kind does not start here.

## Quality
- Fix the cause. Never skip, disable or weaken a test to get green. A new check must be seen
  failing on the bad case and passing on the good one.
- No secrets. No model names in files. Docs describe what exists, in plain words, without
  numbers that go stale.
- Run `make -C <component> lint test-unit` for each component touched, and `make check-docs` if
  you changed Markdown.

## Finish
- Commit on your branch, with a clear message, and the attribution lines from your own
  instructions (if you have none: `Co-Authored-By: Claude <noreply@anthropic.com>`).
- Do NOT push, open a pull request, comment on GitHub, merge, or change any GitHub setting.
- If you cannot finish, commit nothing half-working: report what blocks you.
- Report, briefly: branch and commit hash; what changed and why; checks run with their real
  results; what was not run and why; proposed CHECKLIST text; conflicts with open pull requests; anything
  the owner must decide.
