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
| 12 | Open the pull requests of the finished branches (portal step 1, lineage, demo, Trino), and merge each one when it is green? | yes, one at a time | **out of date in part:** these four are in `main` since [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| 13 | Redis 8 or 7.2 in Airflow's docker compose? Only used on a laptop | 7.2, as in Airflow's own file: Redis changed its license | a one-line change | |
| 9 | After its dashboards read gold, may Metabase lose its access to the source databases? | yes | O6, the last step | |
| 17 | The portal reads Airflow with a password, and Airflow then accepts the password of **every** user on its API ([why](../k8s/charts/airflow/README.md#the-user-of-the-data-portal)). Keep that on in the local cluster? | yes on a laptop; off on AWS | "Last run" in the portal | |
| 18 | Airflow's chart starts with the user `admin` and the password `admin`. Change it before a shared cluster or AWS? | yes | a small change in the chart; before O1 | |
| 20 | A new column in a source that nobody described: does it stop the pipeline before gold, or stay a line in a [report](../analytics/README.md#columns-that-nobody-described)? | a report, until the live tables are described | one option in the pipeline | |
| 21 | In Metabase, may everybody who logs in edit, or only view? A new Metabase lets everybody edit | – | the rights of the group *All Users*, before other people use it | |

## Needs some thought

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 4 | Where do alerts go: Slack, e-mail or a pager? | – | O20 | |
| 5 | Data quality: our own rules, a tool, or both? ([details](detailed-todo/data-quality.md#what-the-owner-decides)) | both: our rules before the write, dbt tests after it | O17 | |
| 6 | Which personal columns does the platform need ([proposal per column](detailed-todo/data-quality.md#proposal-per-column)), and does deleting a customer erase the data in the lake too? | keep only what a report uses. How fast to erase: ask whoever answers for privacy | O23, masking in O17 | |
| 7 | Rows that MySQL deletes through `ON DELETE CASCADE` stay in the lake: solve it, or accept it? | – | O24 | |
| 8 | Portal: which GitHub identity opens its pull requests, and which sign-in does the company use? | the sign-in the company already has | portal steps 10 and 13 | |
| 10 | Are the [proposed definitions](business-rules.md#proposed-not-confirmed-by-the-owner) of sales, refunds and dates right? | they are what the tables do today | trust in the gold numbers | |
| 19 | May people ask the clean (silver) tables with SQL and in the portal, and who? Some hold personal data ([question 6 there](detailed-todo/query-engine.md#what-the-owner-decides)) | first only tables without personal columns | "Combine tables" with real data, and the orders behind a number (portal step 8) | |
| 22 | Who writes what the eight live tables and their columns mean, and marks the personal ones? | – | T9 of the [plan](self-service-plan.md#t9-describe-the-live-tables), and rows of these tables in the portal (O42) | |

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
