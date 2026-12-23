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
| 13 | Redis 8 or 7.2 in Airflow's docker compose? Only used on a laptop | 7.2, as in Airflow's own file: Redis changed its license | a one-line change | |
| 9 | After its dashboards read gold, may Metabase lose its access to the source databases? | yes | O6, the last step | |
| 17 | The portal reads Airflow with a password, and Airflow then accepts the password of **every** user on its API ([why](../k8s/charts/airflow/README.md#the-user-of-the-data-portal)). Keep that on in the local cluster? | yes on a laptop; off on AWS | "Last run" in the portal | |
| 18 | Airflow's chart starts with the user `admin` and the password `admin`. Change it before a shared cluster or AWS? | yes | a small change in the chart; before O1 | |
| 20 | A new column in a source that nobody described: does it stop the pipeline before gold, or stay a line in a [report](../analytics/README.md#columns-that-nobody-described)? | a report, until the live tables are described | one option in the pipeline | |
| 21 | In Metabase, may everybody who logs in edit, or only view? A new Metabase lets everybody edit | – | the rights of the group *All Users*, before other people use it | |
| 23 | Look at *Actions → Caches* on GitHub: which total and which limit does the page show? | – | O46: it confirms the cause. Entries of more than 1 GB for Spark are from before the repair, and you may delete them. Claude may not read this page | |
| 24 | Was the applier of a real table ever started with `--reset-offsets earliest` after a snapshot, or has a source numbers with more than 28 digits? | – | if yes, [repair those tables](../cdc/README.md#rows-that-an-older-version-left-wrong) | |
| 25 | Keep the compiler setting of `rust-silver` that builds faster and needs 2 to 4 % more instructions when it runs? | yes | nothing; "no" takes it back | |
| 29 | May Claude review and merge the updates that Dependabot proposes, when all checks are green? | yes | [#100](https://github.com/JoaoHFerreira/data_stack/pull/100), which is green, and the later ones | |
| 30 | May Claude repair O55 now? It can be tested without an AWS account, but everything for AWS is parked | yes | O55: the setup of the source databases on AWS | |
| 31 | Will you read questions that arrive as public GitHub issues? | yes, if you look at GitHub each week; else wait for portal step 10 | T3 of the [plan](self-service-plan.md#t3-a-question-that-reaches-a-person): two forms in plain words | |
| 39 | May the branches that are already merged be deleted, and may GitHub delete each new one after its merge? About ninety are left over | yes: nothing is lost, their changes are in `main` | a clear list of what is really open | |
| 32 | Can you run the [demo](demo.md) once on a computer with Docker, or give Claude such a computer? | yes | O18: the real numbers for memory and time | |
| 41 | Portal: build the [connectors](detailed-todo/connectors.md#steps), one interface per kind of tool, before new features? People see nothing new | yes: sending a request then becomes an ability of a connector, not one more module that knows Airflow | O61, steps 1 and 2 | |
| 42 | May the portal write a branch in the local copy of the repository until GitHub is connected? | yes: only new files, never on `main`, nothing is pushed | O61, steps 3 and 4: "Bring data in" for real on a laptop, without question 8 | |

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
| 22 | Who writes what the eight live tables and their columns mean, and marks the personal ones? | Claude proposes a text for each, you check it | T9 of the [plan](self-service-plan.md#t9-describe-the-live-tables), and rows of these tables in the portal (O42) | |
| 26 | Should more live tables keep every change (the change log)? Today only *Orders (live)* does. With it, a row can be followed to the exact message; it also keeps personal data that the source deleted | only where somebody needs the history, and after question 6 | one line per table | |
| 27 | Should lineage also read the questions that people save in Metabase itself? | wait until people use Metabase | a connection with a key that can read all of Metabase | |
| 28 | Should the silver engines also write down the type that each column had before the cleaning? Then lineage knows it for older runs too | wait: with the lake connected the portal knows it for the last run | a change of the job contract, in three engines | |
| 33 | How does somebody reach the data team? One shared address or channel; the repository is public, so not a private one | later, while you are the only owner | T6 of the [plan](self-service-plan.md#t6-an-owner-you-can-reach); the same address can serve question 4 | |
| 38 | Do the [words of the portal's search](../portal/search-words.txt) mean what your company means? For example *revenue*, *turnover* and *income* find *Daily sales* | yes for now; correct them when somebody searches in vain | nothing; a changed word is one line | |
| 34 | On AWS, how do Airflow and Metabase get a new database password when RDS replaces it: users of their own, or something that copies it? | users of their own, with passwords that only we replace | O56, with O1 | |
| 35 | On AWS, keep the group of cheaper machines, which needs an autoscaler, or remove it? | remove it until one night's work does not fit on the normal machines | O57, with O1 | |
| 43 | Which tool do you expect to add or replace first: another orchestrator, database, dataviz tool or query engine? | without an answer: Athena, which is [already proposed](detailed-todo/query-engine.md) | the interface that a second tool tests first | |

## Direction

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 11 | Self-service for our own company, or a product to sell? And who is the first real user? ([details](detailed-todo/self-service.md#what-the-owner-decides)) | our own company first | the order of the portal steps | |
| 14 | Is there an AWS account for a development environment? | parked: only local work for now | O1, O5, O28, O29, the AWS half of O6 | |
| 15 | In which order do the [roadmap](ROADMAP.md#to-decide) chapters come? Reading only what changed (O38) is the largest one | – | O38, then O39 | |
| 16 | Which of the other tasks of the [self-service plan](self-service-plan.md) do you want: T10, T12, T13 and T15? T3, T6, T9 and T14 have their own question | T10 yes; T12, T13 and T15 later | the tasks answered with yes | |
| 36 | May an assistant ask the catalog, read only, before the talk about [agents](ROADMAP.md#chapter-6-agents)? | yes: it gives meanings, never rows | T14 of the [plan](self-service-plan.md#t14-a-catalog-that-an-assistant-can-ask) | |
| 40 | May an agent that finishes a gap start the next one by itself again? | yes, for gaps that wait for nothing | the [rule](../AGENTS.md#rules) that is paused since 2026-12-23 | |
| 37 | Which finished work of the [review table](self-service-plan.md#review-what-was-built-in-this-run) stays, and what goes out again? | all stays | nothing; a "no" takes it back | |

Smaller choices of a single topic stay in its design: [query engine](detailed-todo/query-engine.md#what-the-owner-decides),
[data quality](detailed-todo/data-quality.md#what-the-owner-decides) and
[self-service](detailed-todo/self-service.md#what-the-owner-decides). Each has a recommendation there, and
none is decided until the owner answers.
