---
name: gap-analysis
description: Review this repository for what is missing, rank each gap by complexity, choose a Claude model tier for it, and say what can run in parallel. Can also start agents that fix chosen gaps, each on its own branch. Use when the owner asks what is missing, where the project stands, what to do next, which model a task needs, or asks to run several gaps in parallel.
argument-hint: "[review | table | run <ids or number>]"
---

# Gap analysis

| Asked for | Do |
|---|---|
| `review`, or "what is missing?" | steps 1 to 4 |
| `table`, or "list the gaps" | step 1, then step 3 from the documents |
| `run O10 O16`, or "start 5 gaps" | step 1, step 3 for those gaps, then step 5 |

Nothing given: do `table`, and offer the other two in one line.

## 1. Read where things stand

1. `git fetch origin main`, and read these files from `origin/main`, not from an old branch:
   `docs/CHECKLIST.md` (status, "Decisions"), `docs/QUESTIONS.md` (what waits for the owner), `docs/GAPS.md`
   (evidence and fixes) and `docs/ROADMAP.md`.
2. List the open pull requests, and the branches that are not merged: `git fetch origin`, then
   `git branch -r --no-merged origin/main`. A gap that has one of these is in progress: show it so, and do not start it
   again. A branch that is merged says nothing: many of them, also of open gaps, were never deleted.

The documents may be behind the code. Before you report a gap as open, check that it still is.

## 2. Look for gaps (`review` only)

Check each area against the code, not against its documentation:

| Area | Ask |
|---|---|
| Tests | Does CI run them, or skip them and stay green? Read the log of a recent run. |
| Integration | Do the parts work together, or only each one alone? |
| CDC | Does it work with the simulator's real schema, for both databases, in a cluster? |
| Data quality | What happens to a rejected row? Who sees the result? |
| Observability | Metrics, dashboards, alerts: does anyone notice a failure? |
| Security | Secrets, local files in Git, branch rules, expired exceptions |
| Dependencies | Is every package folder and image watched for updates? |
| Documentation | README.md and AGENTS.md per folder, one index, diagrams, a demo |
| Pull requests | What can be merged, what is stuck, and why |

For each gap keep the evidence (a file and line, a command and its output, or a CI run) and a
proposed fix. "Not tested" and "broken" are different: say which. If something could not be
checked, write that down instead of guessing.

## 3. Build the table

One row per gap, easiest first:

| ID | Gap | Complexity | Model | Needs first | Why |
|---|---|---|---|---|---|

**Complexity and model tier.** If two levels fit, take the higher one:

| Complexity | The work | Model |
|---|---|---|
| Low | mechanical, or a copy of something that exists; a wrong result is easy to see | `haiku` |
| Medium | one component; needs its code to be understood, and new tests | `sonnet` |
| High | several components or engines, infrastructure, or a failure that is hard to see | `opus` |
| Very high | a design that is hard to reverse, or a change to a contract every engine implements | `fable` to design, `opus` to build |

- Judge by the cost of a mistake, not by the number of lines. Branch rules are a few lines of
  JSON that can lock the owner out: Medium.
- Split a gap whose parts differ (O17: using the quarantine is Medium, storing results is High).
- These are tiers, not versions. If the owner asks about versions or prices, look them up; do
  not answer from memory.
- Say that the levels are a judgment, not a measurement.

**Needs first.** Name the gap, pull request, decision or account it waits for. Then say what can
start now, and which gaps edit the same files.

## 4. Record it (`review` only)

- `docs/CHECKLIST.md` holds the status: one row per gap, with the next free `O` number.
- `docs/GAPS.md` holds the table of step 3 with complexity and model tier, the evidence, the fix and
  the order of work. The owner reads it to choose the model of the next session.
- Run `make check-docs`, and show the result to the owner. Commit, push or open a pull request
  only when asked.

## 5. Run gaps in parallel (`run` only)

Start agents only when the owner asked for it in this conversation, or when the [delegate](../../agents/owner-delegate.md) chose the gaps. The repository allows two
tasks at a time; a higher number needs the owner's own words.

1. **Choose.** Take only gaps that can start now. Leave out those waiting for a decision, an
   account or unfinished work, and tell the owner which and why. If fewer can start than were asked
   for, say so; do not fill the number with work that is not ready.
2. **Prepare the machine once.** Check cores, memory and disk. Start the services with
   `scripts/dev-services.sh up`; the agents must not. Give the databases to one gap and heavy
   builds (Rust, Spark, images) to one gap.
3. **Write the brief.** Copy [references/agent-brief.md](references/agent-brief.md) to the
   scratchpad and fill in the parts in `<angle brackets>`.
4. **Start one agent per gap**, all in one message, with `isolation: "worktree"`, the `model` of
   its tier, and the branch `claude/gap-<id>-<short-name>`. Each prompt has: the path of the
   brief, the goal in one sentence, the scope, what other agents are doing in nearby files, how to
   prove the fix, and what cannot be tested here.
5. **Check every result yourself** before you call it done: read the diff, run the component's
   tests, and confirm that a new check fails on the bad case. An agent's report is a claim.
   If a model fails the same check twice, move the gap up one tier.
6. **Add the shared documents.** On each branch, remove the gap's section from `docs/GAPS.md` and
   update its row in `docs/CHECKLIST.md`.
7. **Report** a table: gap, branch, result, checks, what was not tested, decision needed. Pushing,
   opening pull requests and merging each need a yes of the owner or the delegate. When the owner asked for one pull request per
   agent, change the last part of the brief so that the agent pushes its own branch and opens it; merging stays with you.
8. **Start the next** when the delegate chose it ([AGENTS.md](../../../AGENTS.md#rules)). Keep the number of agents the same, and take only gaps
   that wait for nothing.
9. **Merge one at a time.** All of them edit the same two documents, so update the next branch
   from `main` after each merge.
