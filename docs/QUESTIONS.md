# Questions for the owner

Every decision that waits, in one place. The owner looks once a week; in between the [delegate](../.claude/agents/owner-delegate.md) answers what its
page allows, and the rest waits for the owner. Nothing here is urgent: other work goes on.

**To answer:** write in the last column, or tell Claude, for example "question 1: yes". An empty column
means not answered. Afterwards the decision moves to [Decisions](CHECKLIST.md#decisions) and its row leaves
this page.

## Quick: yes or no

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 2 | Turn on private vulnerability reporting and Dependabot security updates? | yes | O40 | |
| 3 | Turn on the protection of `main`: a pull request and green checks, no approval? | yes | O9 | |
| 13 | Redis 8 or 7.2 in Airflow's docker compose? Only used on a laptop | 7.2, as in Airflow's own file: Redis changed its license | a one-line change | |
| 9 | After its dashboards read gold, may Metabase lose its access to the source databases? | yes | O6, the last step | |
| 17 | The portal reads Airflow with a password, and Airflow then accepts the password of **every** user on its API ([why](../k8s/charts/airflow/README.md#the-user-of-the-data-portal)). Keep that on in the local cluster? | yes on a laptop; off on AWS | "Last run" in the portal | |
| 18 | Airflow's chart starts with the user `admin` and the password `admin`. Change it before a shared cluster or AWS? | yes | a small change in the chart; before O1 | |
| 20 | A new column in a source that nobody described: does it stop the pipeline before gold, or stay a line in a [report](../analytics/README.md#columns-that-nobody-described)? | a report, until every table is described | one option in the pipeline | |
| 21 | In Metabase, may everybody who logs in edit, or only view? A new Metabase lets everybody edit | – | the rights of the group *All Users*, before other people use it | |
| 24 | Was the applier of a real table ever started with `--reset-offsets earliest` after a snapshot, or has a source numbers with more than 28 digits? | – | if yes, [repair those tables](../cdc/README.md#rows-that-an-older-version-left-wrong) | |
| 25 | Keep the compiler setting of `rust-silver` that builds faster and needs 2 to 4 % more instructions when it runs? | yes | nothing; "no" takes it back | |
| 30 | May Claude repair O55 now? It can be tested without an AWS account, but everything for AWS is parked | yes | O55: the setup of the source databases on AWS | |
| 31 | Will you read questions that arrive as public GitHub issues? | yes, if you look at GitHub each week; else wait for portal step 10 | T3 of the [plan](self-service-plan.md#t3-a-question-that-reaches-a-person): two forms in plain words | |
| 39 | May the branches that are already merged be deleted, and may GitHub delete each new one after its merge? About ninety are left over | yes: nothing is lost, their changes are in `main` | a clear list of what is really open | |
| 32 | Can you run the [demo](demo.md) once on a computer with Docker, or give Claude such a computer? | yes | the real numbers for memory and time in that page | |
| 47 | In the portal, may everybody who has a role see who has which role? Until you answer, only an admin sees it | yes: then somebody notices an admin who gives themselves a role | other people may sign in to a portal with [roles](../portal/README.md#people-and-roles); needs 48 too | |
| 48 | When somebody leaves, may the portal remove their name after 90 days, and from the backups at most 30 days later? Until you answer, a name stays | yes | the same; needs 47 too | |
| 49 | May the portal keep three more things about people: who sent which request, who asked to see a table with their reason and the answer, and who looked at which table? Never a row or a value. The last one for 90 days, then only a count per table without names | yes to all three. A smaller choice: only the first two | [steps 4 and 5](detailed-todo/numbers-access-api.md#2-sign-in-and-roles): names on Requests, and access that ends by itself | |
| 50 | For [keys of an API](detailed-todo/data-api.md#what-is-kept-about-people), may the portal keep who asked for one, for which application and why, and who said yes or no? Until one year after the key ended or was refused. The key itself is never kept | yes: else nobody knows whom to ask before an API changes | the keys, step 3d; needs a second person | |
| 51 | May an approver of a domain give a key for its APIs, never to themselves, for at most one year? | yes | the same | |

## Needs some thought

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 4 | Where do alerts go: Slack, e-mail or a pager? | – | O20 | |
| 5 | Data quality before the write: a limit for missing values and masking, in our own three engines? (After the write we use dbt tests.) ([details](detailed-todo/data-quality.md#what-the-owner-decides)) | yes, both | O17 | |
| 6 | Which personal columns does the platform need ([proposal per column](detailed-todo/data-quality.md#proposal-per-column)), and does deleting a customer erase the data in the lake too? | keep only what a report uses. How fast to erase: ask whoever answers for privacy | O23, masking in O17 | 2026-12-29: unused personal columns are no longer copied, in no layer; nothing old to erase, because no lake was ever in real use. Still open: erasing a customer |
| 8 | Portal: which sign-in does the company use? Two smaller questions wait with it: [who gives a role, and how long we keep who looked at what](detailed-todo/portal-database.md#what-the-owner-decides) | the one that the company already has, through OpenID Connect, a standard that most of them speak | portal step 13 ([steps](detailed-todo/numbers-access-api.md#2-sign-in-and-roles)) | 2026-12-29: build it on OpenID Connect and test it with Keycloak. Still open: which one the company uses |
| 26 | Should more live tables keep every change (the change log)? Today only *Orders (live)* does. With it, a row can be followed to the exact message; it also keeps personal data that the source deleted | only where somebody needs the history, and after question 6 | one line per table | |
| 27 | Should lineage also read the questions that people save in Metabase itself? | wait until people use Metabase | a connection with a key that can read all of Metabase | |
| 28 | Should the silver engines also write down the type that each column had before the cleaning? Then lineage knows it for older runs too | wait: with the lake connected the portal knows it for the last run | a change of the job contract, in three engines | |
| 33 | How does somebody reach the data team? One shared address or channel; the repository is public, so not a private one | later, while you are the only owner | T6 of the [plan](self-service-plan.md#t6-an-owner-you-can-reach); the same address can serve question 4 | |
| 41 | May the clean table `orders` be read with SQL **without its personal column** (`customer_id`)? The currency of items and refunds is only in `orders`, so today the portal cannot show a sales or refund amount before a table is built ([why](detailed-todo/portal-connections.md#checkpoints)) | yes, as a separate table without it: a mark that somebody forgets shows a column, but that is so today too | real rows for every choice in "Combine tables", and *Explain* down to the orders | |
| 38 | Do the [words of the portal's search](../portal/search-words.txt) mean what your company means? For example *revenue*, *turnover* and *income* find *Daily sales* | yes for now; correct them when somebody searches in vain | nothing; a changed word is one line | |
| 34 | On AWS, how do Airflow and Metabase get a new database password when RDS replaces it: users of their own, or something that copies it? | users of their own, with passwords that only we replace | O56, with O1 | |
| 35 | On AWS, keep the group of cheaper machines, which needs an autoscaler, or remove it? | remove it until one night's work does not fit on the normal machines | O57, with O1 | |

## Direction

| # | Question | Recommended | What it starts | Answer |
|---|---|---|---|---|
| 11 | Self-service for our own company, or a product to sell? And who is the first real user? ([details](detailed-todo/self-service.md#what-the-owner-decides)) | our own company first | the order of the portal steps | |
| 14 | Is there an AWS account for a development environment? | parked: only local work for now | O1 with all its parts | |
| 15 | In which order do the [roadmap](ROADMAP.md#to-decide) chapters come? Reading only what changed (O38) is the largest one | – | O38, and then loading a past day again | |
| 36 | May an assistant ask the catalog, read only, before the talk about [agents](ROADMAP.md#chapter-6-agents)? | yes: it gives meanings, never rows | T14 of the [plan](self-service-plan.md#t14-a-catalog-that-an-assistant-can-ask) | |
| 37 | Which finished work of the [review table](self-service-plan.md#review-what-was-built-in-this-run) stays, and what goes out again? | all stays | nothing; a "no" takes it back | |

Smaller choices of a single topic stay in its design: [query engine](detailed-todo/query-engine.md#what-the-owner-decides),
[data quality](detailed-todo/data-quality.md#what-the-owner-decides) and
[self-service](detailed-todo/self-service.md#what-the-owner-decides). Each has a recommendation there, and
none is decided until the owner answers.
