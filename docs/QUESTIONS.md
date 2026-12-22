# Questions for the owner

Every decision that waits for the owner, in one place. Nothing here is urgent: work that needs an answer
waits, and other work goes on.

**To answer:** write in the last column, or tell Claude, for example "question 1: yes". An empty column
means not answered. Afterwards the decision moves to [Decisions](CHECKLIST.md#decisions) and its row leaves
this page.

## Quick: yes or no

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 1 | Which license: Apache 2.0 or MIT? | Apache 2.0 | O15: others may use the code | |
| 2 | Turn on private vulnerability reporting and Dependabot security updates? | yes | O40 | |
| 3 | Turn on the protection of `main`: a pull request and green checks, no approval? | yes | O9 | |
| 12 | Open the pull requests of the finished branches (portal step 1, lineage, demo, Trino), and merge each one when it is green? | yes, one at a time | the four are part of pull request [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| 13 | Redis 8 or 7.2 in Airflow's docker compose? Only used on a laptop | 7.2, as in Airflow's own file: Redis changed its license | a one-line change | |
| 9 | After its dashboards read gold, may Metabase lose its access to the source databases? | yes | O6, the last step | |

## Needs some thought

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 4 | Where do alerts go: Slack, e-mail or a pager? | – | O20 | |
| 5 | Data quality: our own rules, a tool, or both? ([details](detailed-todo/data-quality.md#what-the-owner-decides)) | both: our rules before the write, dbt tests after it | O17 | |
| 6 | Which personal columns does the platform need ([proposal per column](detailed-todo/data-quality.md#proposal-per-column)), and does deleting a customer erase the data in the lake too? | keep only what a report uses. How fast to erase: ask whoever answers for privacy | O23, masking in O17 | |
| 7 | Rows that MySQL deletes through `ON DELETE CASCADE` stay in the lake: solve it, or accept it? | – | O24 | |
| 8 | Portal: which GitHub identity opens its pull requests, and which sign-in does the company use? | the sign-in the company already has | portal steps 10 and 13 | |
| 10 | Are the [proposed definitions](business-rules.md#proposed-not-confirmed-by-the-owner) of sales, refunds and dates right? | they are what the tables do today | trust in the gold numbers | |

## Direction

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 11 | Self-service for our own company, or a product to sell? And who is the first real user? ([details](detailed-todo/self-service.md#what-the-owner-decides)) | our own company first | the order of the portal steps | |
| 14 | Is there an AWS account for a development environment? | parked: only local work for now | O1, O5, O28, O29, the AWS half of O6 | |
| 15 | In which order do the [roadmap](ROADMAP.md#to-decide) chapters come? Reading only what changed (O38) is the largest one | – | O38, then O39 | |
| 16 | Which tasks of the [self-service plan](self-service-plan.md) do you want: yes, later or no? | T1, T5 and T8 first | the tasks answered with yes | |

Smaller choices of a single topic stay in its design: [query engine](detailed-todo/query-engine.md#what-the-owner-decides),
[data quality](detailed-todo/data-quality.md#what-the-owner-decides) and
[self-service](detailed-todo/self-service.md#what-the-owner-decides). Each has a recommendation there, and
none is decided until the owner answers.
