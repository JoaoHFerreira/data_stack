# Status and open points

Read [Open points](#open-points) for what is left and [Components](#components) for what each
part does and what it lacks. How it was built is in the pull requests and in Git.

Legend: ✅ done · 🟡 in progress · ⬜ not started · ⏸ parked

## Open points

| ID | What | Needs | Status |
|---|---|---|---|
| O1 | Nothing runs on AWS yet. Eight parts are known to be missing or wrong there: images (O28), pipelines (O29), query engine and dashboard (O6), rights of the portal (O45), database users (O55), changed passwords (O56), cheaper machines (O57), and Kafka on MSK with IAM (O5) | the owner: AWS account IDs, repository variables and environments ([ci/README.md](../ci/README.md#github-settings-to-configure)). Then [the parts, and the order of the first deployment](GAPS.md#o1-first-aws-deployment) | ⏸ |
| O9 | `main` is not protected | the owner: apply the rulesets, which are ready for one maintainer | 🟡 |
| O17 | Data quality: of the CDC tables only the keys and one link are checked; source and lake are not compared, shared rules are repeated | the owner: the decisions in [data-quality.md](detailed-todo/data-quality.md#what-the-owner-decides) | 🟡 batch silver done; the keys of the live tables are [checked each night](../quality/README.md) |
| O20 | Alerts reach nobody, and nobody notices when the cluster is gone | the owner: where alerts go; then an outside check | 🟡 proven on kind |
| O23 | Personal data is not masked, and stays in CDC tables after a customer is deleted | the owner: whether a delete erases them, and how fast. Unused personal columns are no longer copied, and no lake in real use holds old values. A test lake from before 2026-12-29 can: [the runbook](../cdc/docs/runbook.md#remove-a-column) | ⬜ |
| O38 | Every night reads every table in full, and there is no safe way to load a past day again | a talk with the owner, then a design | ⬜ |
| O40 | Private reporting of weaknesses and Dependabot security updates are off | the owner: two settings ([how](GAPS.md#o40-security-settings-of-the-repository)), in a second wave | 🟡 `SECURITY.md` is there |

Evidence, fixes, complexity, model and order: [GAPS.md](GAPS.md). Closed numbers are not used again; the next free one is O63.
The numbers O5, O6, O28, O29, O45 and O55 to O57 are parts of O1, and O39 is a part of O38.
Three numbers left the list because they are no gaps: O7 is an exception with an end date in [ci/trivyignore](../ci/trivyignore), and CI is red after it;
O18 is a measurement that nobody has made ([demo.md](demo.md#what-you-need), question 32); O30 is the plan of the portal
([what is next](detailed-todo/portal-connections.md#checkpoints)).

## Waiting for the owner

Every open question, with a recommendation and a place for the answer: [QUESTIONS.md](QUESTIONS.md).

## Decisions

| Date | Decision |
|---|---|
| 2026-12-31 | In the portal, everybody who has a role may see who has which role ("47. Yes"). Not built: today only an admin sees it |
| 2026-12-31 | When somebody leaves, the portal removes their name after 90 days, and from the backups at most 30 days later ("48 yes"). Not built |
| 2026-12-31 | The portal may keep who sent which request, who asked to see a table with the reason and the answer, and who looked at which table, the last one for 90 days and then only a count per table. Only admins see it: "49, yes makes sense but visible only for admins right?". Not built |
| 2026-12-31 | The portal may keep who asked for a key of an API, for which application and why, and who answered, until one year after the key ended or was refused. Only admins see it: "50, yes but again only for admins". Not built |
| 2026-12-31 | An approver does not give keys for APIs yet: "51 in the future yes, but for now no, but this must be right to remember later, will be in the future because we need more mature in data , thinking this this could should be a feature flag to enable and disable easily". So keys get [a switch](detailed-todo/data-api.md#the-switch) that is off, and question 53 of [QUESTIONS.md](QUESTIONS.md#direction) keeps it in view |
| 2026-12-30 | Delegate: "Give data to an app" writes the file of an API. Only a builder of the domain of the table may send it. A very fine split is a warning and no refusal, because a person reviews it. To take it back, revert its pull request |
| 2026-12-30 | Delegate: the next task is that *Give data to an app* writes a file of an API on a new branch, for a person to review. It starts before the move into the project in Claude, after the owner said "Start". To take it back, choose another |
| 2026-12-30 | Delegate: whoever may see a table sees its APIs in the portal, and for everybody else they are nowhere in the answer. To take it back, revert #200 |
| 2026-12-30 | Delegate: no key of an API is built until the questions 47 to 51 are answered and a second person uses the platform. The [design](detailed-todo/data-api.md#keys) is written |
| 2026-12-30 | Delegate: the API asks Trino as a user of its own, `data-api`, which reads only gold. The name is no setting, or a setting could give more rights. To take it back, revert #198 |
| 2026-12-30 | Delegate: one line in its file stops one API at once, for repairs only: an API that will not come back gets a last day. To take it back, revert #199 |
| 2026-12-30 | Delegate: Metabase is updated later, in one pull request, after a trial with an old database and a backup. `pyarrow` 27 comes in one pull request for all components, after its release notes were read |
| 2026-12-30 | The work goes on in a project in Claude ("Let's create in Claude for it"); [how it moves](HANDOVER.md) |
| 2026-12-30 | The portal may keep the id and the name of people who sign in, in a database of its own, without the e-mail address ("2yes", question 45) |
| 2026-12-30 | The first API may be built, only on this computer and without keys ([design](detailed-todo/data-api.md)): the owner said "1yes" (question 46) |
| 2026-12-30 | Delegate: the tables for people and roles are made before the server uses them. An ended role cannot change, and the server's user can delete nothing. To take it back, revert its pull request: no real person is stored |
| 2026-12-30 | Delegate: an admin gives and takes roles on a page of the portal; until the owner has decided how long a name stays and who sees the list, only the owner signs in to a portal with a database. An admin is always admin of every domain. To take it back, leave out the settings; names that were stored stay until somebody deletes them |
| 2026-12-30 | Delegate: with people and roles switched on, the role is checked on every address of the portal, and nobody sees a table without one, also not an admin. It opens the portal to nobody else: that waits for questions 47 and 48. To take it back, leave out the settings |
| 2026-12-30 | Delegate: an API as a whole can end, at least 90 days after it is announced; its file stays for good, so its address never means something else. To take it back, revert it before the first API has ended |
| 2026-12-30 | Delegate: the first API gives net sales, orders and average order value by day, currency and channel, with exact money and one question at a time. To take it back, revert its pull request: no application depends on it |
| 2026-12-21 | Reliability of every data pillar comes before the agent layer; each roadmap chapter is discussed before it starts |
| 2026-12-21 | One pull request per open point, with What, Why and Reference docs, and the change recorded in AGENTS.md |
| 2026-12-21 | Local and CI lake: Pigsty's community build of MinIO, because MinIO no longer publishes free images |
| 2026-12-21 | Code style: object oriented, semantic names, comments only for decisions ([code-style.md](code-style.md)) |
| 2026-12-22 | The Kaggle downloader is not part of the platform any more: CLI, pipeline and image removed (this closed O11) |
| 2026-12-22 | The end-to-end test runs on every pull request that affects it, not only on `main` and at night |
| 2026-12-22 | There is one maintainer, so `main` needs a pull request and green checks, not an approval |
| 2026-12-22 | Gold: a cancelled order is not a sale; a refund counts on the day of the refund; days are UTC ([business-rules.md](business-rules.md)) |
| 2026-12-22 | When a gap is finished, the next open one starts without asking ([rule](../AGENTS.md#rules)). Paused on 2026-12-23 |
| 2026-12-22 | Only work that can run locally: nothing that needs AWS is started (O1, O5, O28, O29, the AWS half of O6) |
| 2026-12-22 | The data portal is connected to one tool at a time, from the easiest to the most difficult ([list](detailed-todo/portal-connections.md)) |
| 2026-12-22 | [GAPS.md](GAPS.md) names a model for each gap, so that every session starts with the right one |
| 2026-12-23 | Finish what is open and start nothing new. Everything that needs the owner waits in [QUESTIONS.md](QUESTIONS.md), to be answered together later |
| 2026-12-23 | For that day's parallel work the owner allowed five agents at a time, one pull request for each, merged by the coordinating session when green. It is not a standing permission: a new session asks |
| 2026-12-23 | Self-service is the focus. The portal connects to kinds of tools (an orchestrator, an OLTP database, a dataviz tool), and one connector per tool handles what is special about it ([design](detailed-todo/connectors.md)) |
| 2026-12-23 | The connectors come before new features of the portal. Until GitHub is connected, the portal may write a branch in the local copy: only new files, never on `main`, nothing pushed. The second query engine is DuckDB, because it can be tried without AWS ([answers](detailed-todo/connectors.md#what-the-owner-decided)) |
| 2026-12-23 | People may ask a clean table with SQL and in the portal only when it has no personal columns. A table with one stays closed as a whole ([why](detailed-todo/query-engine.md#what-the-owner-decides)) |
| 2026-12-23 | The next parts of the portal are built in [checkpoints](detailed-todo/portal-connections.md#checkpoints), one after the other without asking in between |
| 2026-12-23 | The license is [Apache 2.0](../LICENSE), and the repository stays public |
| 2026-12-23 | The portal opens its pull requests on GitHub with the owner's own account ([what follows](detailed-todo/connectors.md#what-the-owner-decided)) |
| 2026-12-24 | Claude writes what the live tables and their columns mean and which are personal; the owner checks it before the merge. Live tables stay closed for SQL, and their rows are not shown (the last part is replaced on 2026-12-25) |
| 2026-12-25 | Delegate: the portal shows a few rows of live tables, without rows that are marked as deleted, without personal columns and without the columns that say how a change arrived (question 42). To take it back, revert #130 |
| 2026-12-25 | Delegate: raw tables show no rows in the portal, on purpose, and O42 is closed. To be opened again when a named person needs raw rows |
| 2026-12-25 | Delegate: rows that MySQL deletes through `ON DELETE CASCADE` stay in live tables, and O24 is closed. Only *Shipment events (live)* is concerned; the nightly tables are written new each night. To be opened again when a real source deletes this way, or when a check finds such rows |
| 2026-12-24 | The text that a carrier writes (`description` of Shipment events) is personal, in the nightly and in the live table |
| 2026-12-24 | The list of open points names only what can be decided or done now: all of AWS is one row, and the build history is left to Git |
| 2026-12-25 | An agent, the [delegate](../.claude/agents/owner-delegate.md), decides in the place of the owner, who looks once a week. It may also choose new work, so the pause of 2026-12-23 is over. Its page says what stays with the owner, who approved it |
| 2026-12-28 | Delegate: dbt tests, without dbt models, check finished tables. First a trial on *Shipments (live)* and *Shipment events (live)* (part of question 5). To take it back, revert #134 |
| 2026-12-28 | Delegate: the dbt checks run each night in `commerce__live_checks`, paused like the rest of CDC, with the account `silver-runner`, and store their counts in `quality/live` in the format of the silver jobs. An error in a key makes the run red; a message without a parcel stays a warning. The portal shows them in a pull request of its own; the other six live tables wait |
| 2026-12-28 | Delegate: in the portal, a warning of the nightly checks on live tables is yellow, with its number and reason, and does not count as trouble. A `warn` rule of the nightly tables stays red as before. Without a result in 14 days the portal says that the check may be switched off. To take it back, revert #163 |
| 2026-12-28 | Personal columns that no report uses are no longer copied to silver (part of question 6). Bronze followed on 2026-12-29 |
| 2026-12-28 | Delegate: six columns are left out of the nightly silver tables: shipping_address_id, billing_address_id, ship_to_city and ship_to_postal_code of orders, location and description of shipment_events. shipment_events then has no personal column and can be read with SQL. customer_id stays. To take it back, revert #164 |
| 2026-12-28 | Delegate: the nightly checks look at the key of all eight live tables. Links between tables, allowed values and freshness wait. To take it back, revert #167 |
| 2026-12-28 | Delegate: T10 of the self-service plan is wanted, one recipe at a time, first "add a table"; T12, T13 and T15 later (question 16). To take it back, revert #168 |
| 2026-12-28 | Delegate: updates of Dependabot are merged when all checks are green and the delegate has read them (question 29). The first was #100 |
| 2026-12-29 | The unused personal columns also leave bronze and the live tables, with the values that are stored there (part of question 6). Bronze in #172. For the live tables the connectors leave them out, and [the runbook](../cdc/docs/runbook.md#remove-a-column) removes what is stored: the owner starts that on a lake that is in use |
| 2026-12-29 | The order is semantic layer, sign-in with roles, APIs as products, all on the gold tables, our data products ([steps](detailed-todo/numbers-access-api.md)). The sign-in is built on OpenID Connect and tested with Keycloak on a test cluster only (questions 44 and part of 8) |
| 2026-12-29 | No lake is in real use: the platform is a proof of concept and was never deployed. So no old personal values have to be erased |
| 2026-12-29 | Delegate: metrics are files of our own, after a trial of dbt's semantic layer and Metabase's metrics ([why](detailed-todo/numbers-access-api.md#1-semantic-layer)). To take it back, first revert #176, then #175: the files, `tools/check_metrics.py` and its test |
| 2026-12-29 | Delegate: the portal shows the shared numbers and answers with them in *Ask this table*. To take it back, revert #178, then #177 |
| 2026-12-29 | Delegate: a card may use only arithmetic on a shared number, split it only by its `split_by`, and money needs one currency or a split by it (#179). Making this check less strict needs the owner |
| 2026-12-29 | Delegate: net sales, orders and average order value are shared numbers too, with the formulas that their cards had. To take it back, revert #180 |
| 2026-12-29 | Delegate: people can sign in to the portal with OpenID Connect, off by default and without any rights; no other computer can reach the portal, with or without it, until roles are checked. To switch it off, leave out its settings; to take it back, revert its pull request: nothing is stored |
| 2026-12-29 | Delegate: a card of a dashboard takes a shared number by its name, `metric(name)`, and reads only the table of that number. To take it back, revert #176: the cards hold the formula again |
| 2026-12-29 | Delegate: the three concepts that the owner asked for (semantic layer, access by role, APIs as products) are attached to the plan as a [proposal](detailed-todo/numbers-access-api.md), only in documents. The order waits for the owner (question 44); building starts after a yes |
| 2026-12-29 | Delegate: a Dependabot pull request is merged only when every package that it changes in the lock file, not only the one in the title, is at least 7 days old |
| 2026-12-29 | Delegate: the connectors leave out 24 unused personal columns; the stored values stay until the owner starts the runbook. To take it back, revert #173 and ask for a snapshot of the five tables |
| 2026-12-29 | Delegate: bronze names the columns of `orders` and `shipment_events` in `source.query`. Accepted price: a new column of these source tables is not copied and not reported. To take it back, revert #172 |
| 2026-12-28 | Claude defines the business rules that were open, as long as the data is synthetic: the answers are what the tables do today ([business-rules.md](business-rules.md#defined-for-synthetic-data), question 10). Somebody who knows the business confirms them before real data arrives |
| 2026-12-25 | The owner: publish [SECURITY.md](../SECURITY.md) now. The settings of GitHub (question 2) follow in a second wave |

Accepted limits, not planned: Rust silver holds the data in memory; Spark copies each file
once more on S3; Spark images are about 2.6 GB; CDC messages are JSON only; one applier per
table; CDC misses what MySQL deletes through `ON DELETE CASCADE` ([why](../cdc/README.md#limitations)); the portal shows no rows of raw tables, which hold personal columns that the clean ones leave out.

## How this file is kept

A pull request updates the row it changes, here and in the component's `AGENTS.md`. The pull
requests are the log; there is no log to append to. Long work is also saved by
`scripts/checkpoint.sh` (`list`, `restore`), and `scripts/dev-services.sh up` restores the test
services after a restart.

## Components

| Component | Folder | Status | What it does | Limits |
|---|---|---|---|---|
| Airflow DAG factory | `airflow/` | ✅ | One DAG file builds every DAG from YAML; operator factory; pipelines for `commerce`; Airflow 2.11.0. Two files with one name are an error. `make check-pipelines` in `airflow/` names each mistake in a pipeline and its jobs before a container starts, also in CI. Each night it also reports columns that nobody described. Compose stack: starts from a clean database; it writes nothing in the checkout or the home folder, and takes the cluster settings from `AIRFLOW_KUBECONFIG`; checked by `make test-compose` in `airflow/` | not tried with Docker Desktop on a Mac, nor with a real cluster |
| OLTP simulator | `oltp_simulator/` | ✅ | PostgreSQL `commerce` and MySQL `operations`, 9 tables each; repeatable seed with pinned digests; 16 workload scenarios | writes to the two databases are not one transaction |
| Bronze DuckDB | `processors/duckdb/bronze/` | ✅ | Full bronze spec; the default for small and medium tables | image about 725 MB |
| Bronze Spark | `processors/spark/bronze/` | ✅ | Full bronze spec; parallel JDBC reads for large tables | image about 2.6 GB; one extra copy per file on S3 |
| Bronze Rust | `processors/rust/bronze/` | ✅ | Full bronze spec; streams with little memory; 66 MB image | files on S3 up to 4 GiB; TLS only through `engine_options.rust.tls` |
| Silver spec, DuckDB | `processors/duckdb/silver/` | ✅ | [Silver spec](../processors/SILVER_JOB_SPEC.md) and its reference engine | — |
| Silver Spark | `processors/spark/silver/` | ✅ | Same results as DuckDB; for data that must spill to disk | image about 2.6 GB; one extra copy per file on S3 |
| Silver Rust | `processors/rust/silver/` | ✅ | Same results as DuckDB; 178 MB image; the finished image is tested on data, local and in S3 | holds the data in memory; `merge` rewrites the table; no private CA for MinIO |
| DuckDB gold | `processors/duckdb/gold/` | ✅ | Builds the gold tables of `commerce` from silver, and keeps what each rule found in `quality/gold` | DuckDB only; the result must fit in memory; reads Parquet, not Delta |
| Silver conformance | `processors/silver_conformance/` | ✅ | Runs the same jobs on the three engines against golden files; no known differences | CI builds the three engines and fails when one is missing or differs; local disk only, no S3 case |
| CDC | `cdc/` | ✅ | Debezium 3.8 on Kafka 4.4, applier into Delta, about 0.5 s end to end. It never writes an older value over a newer one, also after a restore, keeps every digit of a decimal, and merges the small files of its change log | no MSK IAM login (O5); JSON only; one applier per table; MySQL cascaded deletes are not captured ([accepted](#decisions)); nothing checks the tables (O17). Tables that an older version left wrong are not repaired by themselves ([how](../cdc/README.md#rows-that-an-older-version-left-wrong)). The offsets are committed to Kafka once per batch, without a second try; a restart recovers |
| Kubernetes charts | `k8s/` | ✅ | 10 Helm charts and a shared library; smoke test on kind in CI; Trino, the dashboards on gold and the monitoring are optional | the smoke test covers runtime, MinIO and databases, with seed and workload; Airflow, Trino and Metabase are covered by `e2e/`, Kafka by `e2e/cdc/`, the monitoring by `e2e/observability/`. Newer images: Dependabot, and a weekly workflow for those with a date as tag. On kind the API of Airflow takes the password of every user (question 17); off on AWS |
| End-to-end test | `e2e/` | ✅ | Airflow runs `commerce__lake_daily` on kind; bronze, silver and gold are compared with the sources, gold also in SQL through Trino and in the dashboard of Metabase, and what the server of the data portal answers. Four tables that are asked for in the portal are merged, made by Airflow and compared too. What the portal's keys must not do is tried too. It uses the commands of the [demo](demo.md) | bronze and silver by primary key, gold by value; `commerce__lake_daily` and four pipelines that the portal wrote, no CDC, no AWS |
| Data portal | `portal/` | 🟡 | shows the real tables: meaning, owner, schedule, rules and SQL from the files; rows, size, freshness and check results of clean and ready-to-use tables from the lake; alerts from Prometheus; the last run from Airflow; numbers of gold through Trino or DuckDB, with the rows behind them; links to the dashboards in Metabase; the way back of a column; the tables of the source databases. The search knows everyday words, and a table that nothing checks says so. "Bring data in" and "Combine tables" make the files of a real pipeline and put them on a branch of the local copy (`PORTAL_GIT`), "Give data to an app" the file of an API; "Combine tables" shows the first real rows before that, except when it needs a table with personal columns | the pages are not opened in the cluster, only the server is asked; no rows of raw tables, on purpose; [roles](../portal/README.md#people-and-roles) decide who sees which table and who may send a request; it still listens on this computer only; no image or chart |
| Numbers for applications | `api/` | 🟡 | one API, `commerce/sales`: net sales, orders and average order value for programs on the same computer. In Trino it has a user of its own, which reads only gold. CI proves that it gives the numbers of the portal and the dashboard on Trino and DuckDB, and that a version keeps what it promised. One line in its file stops an API, and the others go on. The portal has a page for each API, with an example that CI asks | no keys, no limits, not deployed; stopping one API needs a restart of the program ([steps](detailed-todo/numbers-access-api.md#3-api-as-a-product)) |
| Checks on finished tables | `quality/` | 🟡 | dbt tests on the eight live tables: keys, and messages without a parcel; run each night by `commerce__live_checks`, only counts are stored, and the portal shows them; tested on MinIO, and on kind beside the appliers | links between tables, allowed values and freshness (O17); not tried on AWS |
| Lineage | `lineage/` | ✅ | command line tool: where a column or a row comes from (batch, CDC, gold, dashboards), and which tables and cards use a column; it says which columns a cleaning step changed when the lake proves their type; the answers about cards are compared with a real Trino in CI; `--json` gives an answer as data, and a name that is nearly right gets a suggestion; also used by the portal | questions that somebody made in Metabase itself are not seen; no single row through the sums of gold; the portal shows columns, not rows |
| Table definitions | `analytics/` | ✅ | one file per silver and gold table, also the live ones (`live: true`, never registered in Trino): meaning, columns, owner, personal data. `make check-tables` in `analytics/` names each mistake in them, also in CI. Numbers that people share are defined once in `metrics/`, checked by `make check-metrics`; the dashboard takes net sales, orders, average order value and the share on time from there, and the portal shows what they mean and answers with them. Three jobs: register gold in Trino, publish the dashboard to Metabase, report columns that nobody described | raw tables have none, on purpose |
| Terraform | `terraform/` | ✅ | 15 modules; environments bootstrap, local, aws-dev, aws-prod; local environment applied on kind in CI | never applied on AWS (O1) |
| CI/CD | `.github/`, `ci/` | 🟡 | Pull requests: only affected components; the images just built are tested. `main`: build, scan, test, publish, sign, deploy. A part that is skipped without a reason is red. Also checks `scripts/` | deployments not configured (O1) |
| End-to-end CDC test | `e2e/cdc/` | ✅ | Both simulator databases → Debezium → Kafka → applier → Delta silver on kind: first copy, changes and a reload, compared by value | one broker, no AWS |
| Alerts test | `e2e/observability/` | ✅ | Breaks a pipeline, an applier and a connector on kind, and waits until their alerts arrive and end | the other alerts are only tested without a cluster; no receiver (O20); no AWS |
