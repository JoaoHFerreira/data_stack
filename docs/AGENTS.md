# AGENTS.md — docs/

Rules for the documents in this folder. Everywhere else: [AGENTS.md](../AGENTS.md) at the root.
Index of every document of the repository: [README.md](README.md).

## Which document does what

| Document | Role | Changed when |
|----------|------|--------------|
| [CHECKLIST.md](CHECKLIST.md) | **tracks** status: open points (`O` numbers), component status, decisions | by the pull request that changes a row; the same row also in the component's `AGENTS.md` |
| [QUESTIONS.md](QUESTIONS.md) | **asks**: every question that waits for the owner, with a recommendation and a place for the answer | when a question comes up; an answered one moves to the decisions in CHECKLIST.md |
| [GAPS.md](GAPS.md) | **explains** what is missing, with the evidence, the proposed fix, the complexity, the model tier and the order | a fix removes its section in the same pull request; it never holds status |
| [self-service-plan.md](self-service-plan.md) | **proposes** improvements for people and assistants, one card per task, and asks the owner about each; also cards to review finished work | the owner decides: a yes gets a row in CHECKLIST.md; a finished or refused card is removed |
| [ROADMAP.md](ROADMAP.md) | lists future topics, not designs | a chapter is discussed with the owner first; its decisions are written there |
| [architecture.md](architecture.md) | **explains** how the parts fit, the decisions and the glossary | when a decision or a part changes |
| [business-rules.md](business-rules.md) | **defines** what the numbers in gold tables and dashboards mean; the only place for these definitions | the owner decides a rule; in the same pull request as the SQL and its tests |
| [component-contract.md](component-contract.md) | the `make` targets every component has | when a target is added or its meaning changes |
| [code-style.md](code-style.md) | the Python and Rust rules that `make lint` enforces | with the lint configuration |
| `recipes/`: [a table](recipes/add-a-table.md), [a gold table](recipes/add-a-gold-table.md), [a quality rule](recipes/add-a-quality-rule.md) | **shows** how to do one common job, on one screen: the files to change, an example to copy, the commands that prove it. Rules stay where they are, behind links | a job needs another file or command. Follow the page yourself, in a copy, before you change it |
| [HANDOVER.md](HANDOVER.md) | **moves** the work into a project in Claude; the only page with notes about one session | temporary: the project removes it |
| [README.md](README.md) | the index: which document answers which question | when a document is added, moved or removed |

Status is written once, in CHECKLIST.md. GAPS.md and ROADMAP.md point to it and do not repeat
it. A pull request that closes an open point updates its CHECKLIST row. What was built, and
when, is in the pull requests and in Git, not in a document.

## Rules for every document here

- **Describe what exists.** Mark what is not built as such. No numbers that go stale (test
  counts, dates of runs), no notes about one session, no model names. The exception is the model tiers of
  [GAPS.md](GAPS.md) and [self-service-plan.md](self-service-plan.md).
- **Link, do not copy.** Point to the file that holds a rule, such as the root AGENTS.md or a
  component's AGENTS.md, instead of repeating it.
- **Every document is reachable.** Each Markdown file in Git must be reached by links from the
  root README.md or AGENTS.md. Add a new document to [README.md](README.md) in the same change.
- **Diagrams.** A Mermaid label with parentheses needs quotes; `<name>` is written `&lt;name&gt;`
  in flowchart labels and as `NAME` in sequence text, which cannot contain `;`. Look at a changed
  diagram on GitHub.
- **Links and anchors** are relative and must resolve; a renamed heading breaks its anchor.
- **File maps.** A file with an extension, or a folder written with its `/`, in a drawing with `├──` must exist. A
  pattern (`*.py`, `<name>`) and a word without extension are not checked. Nothing reports a file that a map leaves
  out.

## How to check

```bash
make check-docs                    # links, anchors, make commands, file maps, Mermaid, reachability from the root docs
make -C ci lint test-unit          # the checker's own tests (ci/tests/test_check_docs.py)
```

`make check-docs` runs on every pull request. A new document needs a link from
[README.md](README.md) or from another reachable document; otherwise the check reports it.
