# Move the work into a Claude project

The owner decided on 30 December 2026 that the work goes on in a project in Claude, and no longer in one long conversation. This page holds what
only that conversation knew. **It is temporary:** the [last step](#steps) removes it.

## Steps

| # | Who | What |
|---|---|---|
| 1 | owner | makes a project in Claude, connects this repository to it, and sends it the [first message](#the-first-message). [What it needs](#what-the-project-needs) |
| 2 | project | reads this page and says in a few lines what is open. It makes **no** scheduled task yet |
| 3 | owner | writes in the old conversation: "The project works, switch off the old scheduled tasks" |
| 4 | old conversation | switches its three off, says so, and starts nothing new |
| 5 | owner | writes in the project: "The old tasks are off, go on" |
| 6 | project | makes its own [three scheduled tasks](#scheduled-tasks), and goes on with the [next task](#not-finished) where the old conversation left it |
| 7 | project | moves what is still open here to where it belongs, and removes this page |

**Only one of the two has scheduled tasks at any time,** or both do the same work and merge at the same moment. Until step 4 the old conversation goes on: it
still writes the weekly report on a Monday, and works on the [task that it started](#not-finished).

### The first message

```text
Read AGENTS.md and docs/HANDOVER.md in the repository data_stack, and do step 2 of that page.
The delegate (.claude/agents/owner-delegate.md) decides in my place, within its limits, and I look once a week.
Tell me what is open and which questions wait for me. Make no scheduled task and start no other work until I say "go on".
```

### What the project needs

The rights to this repository, to push branches and to open and merge pull requests, and a machine with Docker. Only the owner sets rights and connections. On a new
machine: [Starting in a cloud session](../AGENTS.md#starting-in-a-cloud-session).

**Nothing that is needed stays on the old machine.** Its local branches are in `main` or in the pull request of this page, and its checkpoints are of work that was merged
since. Its databases, images and notes can be made again.

## What the project finds in Git

| Question | Where |
|---|---|
| How to work here, and on a new machine | [AGENTS.md](../AGENTS.md) |
| What is open, and what was decided | [CHECKLIST.md](CHECKLIST.md) |
| Who decides, and what only the owner decides | [the delegate](../.claude/agents/owner-delegate.md). It remembers no conversation: everything that counts is in the decisions |
| What the owner was asked | [QUESTIONS.md](QUESTIONS.md). First 47 to 49, for the sign-in, then 50 and 51, for the keys of an API |
| The plan that is being built | [shared numbers, sign-in, APIs](detailed-todo/numbers-access-api.md), and [the API](detailed-todo/data-api.md#in-which-order) |

## Scheduled tasks

Each one starts the delegate as an agent with its page, and does nothing that the page leaves to the owner. Times are UTC.

| Task | When | What it is told |
|---|---|---|
| Weekly report | Mondays, 06:33 | On an up-to-date `main`, let the delegate write *The weekly report* of its page from the facts of the last seven days: pull requests, decisions, CI and CD of `main`, gaps, questions. Check its claims against GitHub. Give the report to the owner, in simple words and their language, with at most three questions. Start no new work |
| Working session | Tuesdays, Thursdays and Saturdays, 05:34 | Repair what is red on `main` or in an open pull request. Then let the delegate decide what waits, and choose **one** next task. Do that one, up to a green pull request. At most two tasks run at a time. Each merge needs the delegate's yes for exactly that commit. Questions for the owner go into the weekly report |
| Update the monitoring charts | once, 4 January 2027, 08:40 | the first row of [Updates that wait](#updates-that-wait) |

## Updates that wait

The rule is that a version is at least seven days old before we take it, by its own date and for every package that changes in a lock file.
Dependabot does not always keep to it. The delegate approves each one.

| What | Pull requests | Not before | What to look at |
|---|---|---|---|
| `kube-prometheus-stack` | #192 | 4 January 2027, 08:20 UTC | Take the newest version that is seven days old by its date at ghcr.io, also if it is not the one of #192. `k8s/scripts/deps.lock` has its version, address and checksum: compare it with the published chart. Say whether the definitions of resources (CRDs) changed. One line in *Upgrades* of [k8s/README.md](../k8s/README.md). `k8s / test` and `e2e-observability / test` must be green |
| `boto3` | #171 | 4 January 2027, 20:20 UTC | every package that changes with it |
| `uv-build` | #139, #146, #149, #150, #151, #153, #155, #157, #158 | – | they should close by themselves. If they are still open on 4 January, ask the delegate |
| `pyarrow` 27 | #138, #144, #145, #147, #148, #152, #154, #156, #159, #160, #161, #162 | when its release notes were read | one pull request for all of them, never one by one |
| Metabase | #188, #189 | after a trial | do not merge them. One pull request changes the chart and the compose file together, after a trial with an old application database and a backup of it |
| npm and Rust, small versions | #190, #191 | seven days after the date of every package that changes | nobody has looked at them yet |

The lock files of `api/` and `portal/server/` change together.

## Not finished

- **The next task, already started in the old conversation** before the move. Look at its pull request or branch first, and do not
  begin it again. Chosen by the delegate: *Give data to an app* in the portal writes a file of an API on a new branch, as *Combine tables* does for
  a table. It starts with half a page of design for the delegate, who asks for this:
  - only a builder of the domain may send it, and only for a gold table that they may see;
  - the file passes the same check as in CI before it is sent, and no message names a hidden table;
  - the page says that a person reviews the file, that the API answers only on that computer, and that keys do not exist;
  - when a split is so fine that one row is one order, the page warns, and the reviewer looks at it.
- **Only the owner signs in to a portal with a database** until the questions 47 and 48 are answered.
- **Opening the portal or an API to other computers** was not asked yet. No answer to 47 to 51 allows it.
- **Keys of an API, and steps 4 and 5 of the sign-in,** wait for the questions 47 to 51.
- **Two lines of `CLAUDE.md` that only the owner changes:** the table of folders has no `api/`, and `quality/` checks eight live tables, not two.
- **For the first weekly report of the project:** the owner's yes to the questions 45 and 46, and to this move, reached the delegate through the old conversation: name
  them, so that the owner can confirm them. The network of the cloud machine refuses arrow.apache.org and www.metabase.com, so
  release notes cannot be read there. The delegate's decisions since 28 December are in the checklist.

## Learned on the way

- A push stops the checks of the commit before it. Collect small corrections into one push.
- Judge `make lint` by its exit code: its output can look clean when it failed.
- After a change of `ci/components.toml`, run `make -C ci test-unit`: a list there says which components each file starts.
- Tests with a lake on S3 fail when `AWS_ACCESS_KEY_ID` is set on the machine. Unset it, and its secret, for the run.
- A test that was killed can leave its container running, and the next run then fails on the port. Remove only a container that you started.
- Look at a changed page in a real browser, wide and narrow: tests do not see black text on black.
