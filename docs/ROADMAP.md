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
- [ ] CDC end to end in a cluster
- [ ] First deployment to AWS dev
- [ ] Tested backup and restore

## Chapter 2: know when it breaks

- [ ] Alerts when a pipeline fails or is late
- [ ] Metrics and dashboards for pipelines, CDC and the cluster
- [ ] Source and lake compared after every load
- [ ] Freshness checks
- [ ] History of data quality results
- [ ] Incremental batch loads
- [ ] Safe backfills

## Chapter 3: one place for tables

- [ ] One table format for all of silver
- [ ] Catalog: which tables exist, what they mean, who owns them
- [ ] Data contracts: columns, meaning, freshness, personal data
- [ ] Schema changes handled on purpose
- [ ] Lineage

## Chapter 4: usable data

- [ ] SQL engine on the lake
- [ ] Gold layer
- [ ] Shared metric definitions
- [ ] Metabase on the lake instead of the source databases

## Chapter 5: controlled access

- [ ] Users, roles and access per table, column and row
- [ ] Personal data marked and masked
- [ ] Audit trail
- [ ] Data API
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
