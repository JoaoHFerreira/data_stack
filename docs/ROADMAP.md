# Roadmap: towards an agentic data platform

The goal: people ask in plain language and get pipelines, dashboards and answers, with an API
on top of the data. Reliability comes first: an agent on top of data nobody can trust, find or
protect gives confident wrong answers.

This is a list of topics, not a design. Each chapter is discussed with the owner before work
starts, and its decisions are then written here. What exists today is in
[architecture.md](architecture.md); open points of the current stack are in
[CHECKLIST.md](CHECKLIST.md#open-points).

## Chapter 1: prove it runs

- [x] One pipeline end to end in a cluster, in CI: database → bronze → silver, started by Airflow
- [x] CDC end to end in a cluster (`e2e/cdc`)
- [ ] First deployment to AWS dev
- [ ] Tested backup and restore

## Chapter 2: know when it breaks

- [x] Alerts when a pipeline fails or is late, proven on kind
- [ ] Alerts sent to people, and a check from outside the cluster (O20)
- [x] Metrics and dashboards for pipelines and CDC
- [ ] Source and lake compared after every load
- [ ] Freshness checks
- [x] History of data quality results
- [ ] Checks on finished tables, CDC included: keys, references, freshness, row counts
- [ ] Incremental batch loads (O38)
- [ ] Safe backfills (O38)

## Chapter 3: one place for tables

- [ ] One table format for all of silver
- [ ] Catalog: which tables exist, what they mean, who owns them. The [portal](../portal/README.md) shows it for batch silver
      and gold, and the meaning of the live tables; the raw tables have no description, on purpose
- [ ] Data contracts: columns, meaning, freshness, personal data
- [x] A new column of a source is reported
- [ ] Schema changes handled on purpose: may a new column stop the pipeline ([question 20](QUESTIONS.md#quick-yes-or-no))
- [x] Lineage of columns
- [x] Lineage of rows of live tables, and of dashboards

## Chapter 4: usable data

- [x] SQL and a dashboard on gold, on a laptop
- [ ] SQL engine on the lake on AWS ([proposal](detailed-todo/query-engine.md))
- [x] Gold layer
- [x] Shared metric definitions, also called a semantic layer ([steps](detailed-todo/numbers-access-api.md#1-semantic-layer))
- [ ] Metabase on the lake instead of the source databases

## Chapter 5: controlled access

- [ ] Users, roles and access per table, column and row. In the portal first ([steps](detailed-todo/numbers-access-api.md#2-sign-in-and-roles))
- [ ] Personal data marked, removed at the source when unused, masked in silver and CDC
- [ ] Tested procedure to delete a person
- [ ] Audit trail
- [ ] Data API, each one a product with an owner, a version and limits: [the first one](../api/README.md) answers on its own computer ([steps](detailed-todo/numbers-access-api.md#3-api-as-a-product))
- [ ] Cost limits

## Chapter 6: agents

- [ ] Questions in plain language, read-only
- [ ] Dashboards from plain language
- [ ] Pipelines from plain language, always as a pull request that a person approves
- [ ] Agent permissions: never more than the user it works for
- [ ] Evaluation of agent answers

## To decide

- [ ] The order of the chapters
- [ ] Who uses it first: our own team or external customers
