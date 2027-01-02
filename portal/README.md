# Data portal

The front door of the platform: a page where people find a table, bring data in, build a gold table,
follow lineage and give data to an app, without knowing this repository or Kubernetes.

**Status: it reads, and it can propose new tables on your own computer.** Home, Data, One table, Lineage and Help show the
real tables of the platform. With [a copy in Git](#requests-as-branches), "Bring data in" and "Combine tables" write a real pipeline, and "Give data
to an app" the file of an API. They put it on a new branch, which a person reviews. Without it all three work with a sample. A CSV file and "Ask for missing
data" are always a sample. A sample says so on top of the page, and nobody receives it.

| Connection | What it shows | Switched on by |
|---|---|---|
| Files of this repository | the tables, their meaning, owner, rules, schedule and SQL | always on |
| [Lineage](#lineage) | where a column comes from | always on |
| [Lake](#lake) | real columns, rows, size, freshness | `PORTAL_LAKE_URI` |
| [Quality results](#quality-results) | what each check found, 14 days back | `PORTAL_LAKE_URI` |
| [Prometheus](#prometheus) | alerts that fire, and how far live tables are behind | `PORTAL_PROMETHEUS_URL` |
| [Source databases](#source-databases) | the tables that nobody brought in yet | `PORTAL_SOURCES` |
| [Metabase](#metabase) | links to the dashboards that read a table | `PORTAL_METABASE_URL` |
| [Trino](#trino), or [DuckDB](#duckdb) | numbers of a gold table, and the rows behind one | `PORTAL_TRINO_URL`, or `PORTAL_DUCKDB` |
| [Airflow](#airflow) | the last run, and which pipelines failed, run or are late | `PORTAL_AIRFLOW_URL` |
| [Git on this computer](#requests-as-branches), or [GitHub](#requests-as-pull-requests-on-github) | requests become branches or pull requests, and which of them were merged | `PORTAL_GIT`, or `PORTAL_GITHUB_REPOSITORY` |
| [OpenID Connect](#signing-in) | the name of the person who signed in | `PORTAL_SIGN_IN_ISSUER` and three more |
| [A database of the portal](#people-and-roles) | who may see which tables, and who may send a request | `PORTAL_DATABASE` and two more |

The portal asks for a kind of tool, such as *an orchestrator*, and one module per tool knows the rest
([connectors](../docs/detailed-todo/connectors.md), also how to add one). One tool of each kind, and any number of databases.

The [end-to-end test](../e2e/README.md#what-it-checks) starts the server next to the installed charts and checks every connection
except Prometheus, with the keys and users that the charts make.

[portal-connections.md](../docs/detailed-todo/portal-connections.md) has the order of the rest, and
[self-service.md](../docs/detailed-todo/self-service.md) lists what a self-service platform needs;
[the table below](#from-the-analysis-to-the-screens) says where each point is.

## Run it

Needs Node 22 and [uv](https://docs.astral.sh/uv/).

```bash
make -C portal serve  # http://localhost:8100: the real tables of this repository
make -C portal run    # http://localhost:5173: only the page, with sample data; reloads while you edit
make -C portal build  # one file, portal/dist/index.html: open it in a browser for the sample
```

`serve` listens on this computer only, also with [roles](#people-and-roles): opening it to others is a decision of the owner. Another port:
`PORTAL_PORT=8200`.

## Where the real data comes from

```mermaid
flowchart LR
    P["airflow/dags/domains<br/>pipelines, rules, SQL"] --> S
    D["analytics/tables<br/>meaning, owner, personal"] --> S
    C["cdc-applier values<br/>live tables"] --> S
    B["docs/business-rules.md<br/>business terms"] --> S
    S["portal/server<br/>GET /api/catalog"] --> W["the page"]
```

The server reads the files again on each visit, and changes none of them. It runs no pipeline. The files
need no password; the tools below that need one say so. What the page cannot know, it says: without the lake, rows, freshness and the results of the checks
are "not connected yet", never a guess. A file that cannot be read is named on the first page; the other tables stay.
If the server does not answer, the page says so and shows no sample instead.

### Search words

The search looks in the names, meanings and columns of the tables. People also use other words. Those are in
[search-words.txt](search-words.txt), one line each:

```
revenue, turnover, income -> daily sales, sales
```

Left: what people type. Right: words that the tables use; the first one counts most. A plural needs no line of its
own. Words after `skip:` are left out of a question. A line says where to look, never that two words mean the same:
[business-rules.md](../docs/business-rules.md) says what a number means.

To add a word, edit the file, add your question to the list in
[search.test.tsx](integration/search.test.tsx), and run `make -C portal serve` again. `make -C portal test-unit` finds a
mistake in the file, and `make -C portal test-integration` a word on the right that no table has. Each names the line.

A table comes first when more of the words are in its name; a typed word counts before a word of the list, and
ready-to-use tables come before the others.

### Source databases

Only the names: every table and column of the PostgreSQL and MySQL databases of the company, their types, keys
and comments, also of tables that nobody brought in yet. Never a row, a number of rows, a size or a default
value. "Sounds personal" is a guess from the name of a column; a person decides.

| Setting | Meaning |
|---|---|
| `PORTAL_SOURCES` | the databases, with commas between them: `postgres://user@host:port/database` or `mysql://user@host:port/database`. Without it, bringing data in stays a sample |
| `PORTAL_SOURCES_PASSWORD` | the password of the user. For one database only: `PORTAL_SOURCES_<DATABASE>_PASSWORD` |

With `?ca=/path/ca.pem` behind an address, the portal only talks to a server that this certificate vouches for.
Use it for every database outside your computer. A database that does not answer is named on the page, and the
others are still there.

**The user.** The administrator of a real database creates `catalog_reader`; the simulator has it already.
PostgreSQL shows the names of all tables to every user that can connect, so it gets nothing else:

```sql
CREATE ROLE catalog_reader LOGIN PASSWORD '<password>' CONNECTION LIMIT 10;
GRANT CONNECT ON DATABASE "<database>" TO catalog_reader;
```

MySQL shows a column only to a user with a right on it. `REFERENCES` is the smallest one: `SHOW VIEW` shows
the tables without their columns, and `SELECT` would show the rows.

```sql
CREATE USER 'catalog_reader'@'%' IDENTIFIED BY '<password>' WITH MAX_USER_CONNECTIONS 10;
GRANT REFERENCES ON `<database>`.* TO 'catalog_reader'@'%';
```

What the databases still show to this user, although the portal never asks for it:

- PostgreSQL: estimated numbers of rows, sizes and default values, and everything that was given to `PUBLIC`.
- MySQL: the same estimates and default values. Also a **histogram**, if somebody made one with
  `ANALYZE TABLE ... UPDATE HISTOGRAM`: it holds values of the column. If
  `SELECT table_name, column_name FROM information_schema.column_statistics` lists a personal column, give the
  right table by table (``GRANT REFERENCES ON `<database>`.`<table>` ``) and leave that table out.

Try it with the simulator (Docker; [its README](../oltp_simulator/README.md) has the rest):

```bash
cd oltp_simulator && cp .env.example .env
docker compose --profile seed run --rm seed
export PORTAL_SOURCES=postgres://catalog_reader@localhost:15432/commerce,mysql://catalog_reader@127.0.0.1:13306/operations
PORTAL_SOURCES_PASSWORD=change-me-catalog make -C ../portal serve
```

Then open "Bring data in": Addresses, Product prices, Suppliers and the purchase orders are not in the platform yet.

### Lake

With the lake connected, a table shows its real columns and types, number of rows, size, when it was last
written, and a few rows. Batch tables are Parquet folders; tables that follow a database (CDC) are Delta and
are read through their log. Such a table is only written when the database changes, so it is never called
late. With very many files the number of rows is "Not known".

Rows are read only when the page of the table is open: at most 20, without personal columns and without
`_record_hash`. A table without a definition in `analytics/tables` shows none, so bronze tables show no rows.
Of a live (CDC) table, a row that is marked as deleted is left out, and the page says that the table keeps such rows. One exception:
a message of a carrier can stay after its parcel was deleted, because MySQL does not report that ([limitations](../cdc/README.md#limitations)). The columns that only say how a change arrived (`_cdc_...`, `_deleted...`) are not in the rows either.

A page says **This table holds personal data** when the definition marks a column as personal.

| Setting | Meaning |
|---|---|
| `PORTAL_LAKE_URI` | `s3://lake`, or a folder. Without it the lake is not connected |
| `PORTAL_LAKE_ENDPOINT` | `http://localhost:9000` for MinIO; empty for AWS |
| `PORTAL_LAKE_REGION` | default `us-east-1` |
| `PORTAL_LAKE_ACCESS_KEY`, `PORTAL_LAKE_SECRET_KEY` | a key that only reads; without them the AWS default chain |

**Rights.** List the bucket, and get objects below `bronze/`, `silver/`, `gold/`, `quality/` and
`_runs/silver/` (what [lineage](#lineage) asks). Not `quarantine/`, where the rejected rows are. On kind the [minio chart](../k8s/charts/minio/README.md) makes
this user, `lake-reader`. On AWS the portal needs `s3:ListBucket` and `s3:GetBucketLocation` on the lake
bucket, `s3:GetObject` on those five prefixes, and `kms:Decrypt` on the key of the bucket. Nothing creates
that role yet.

**On a laptop**, with the lake on kind and after `commerce__lake_daily` has run:

```bash
kubectl -n lake port-forward svc/minio 9000 &
export PORTAL_LAKE_URI=s3://lake PORTAL_LAKE_ENDPOINT=http://localhost:9000
export PORTAL_LAKE_ACCESS_KEY=lake-reader PORTAL_LAKE_SECRET_KEY=minioadmin-dev-only
make -C portal serve  # http://localhost:8100/#table-silver-commerce-orders
```

### Quality results

With the lake connected, a table shows what each check found in the last run, how many rows were rejected,
and each of the last 14 days: passed, failed, or no result (grey), which is not the same as passed.
A table whose last run with results was stopped is never shown as up to date: it says **Last run stopped** on its
page, on Home, in the list, and in the warning on the tables after it. Its page says why when the stored result shows
it: the run found no rows, a check stopped it, or more rows were rejected than the limit allows.
The files are the stored results of the [silver](../processors/SILVER_JOB_SPEC.md#stored-results) and
[gold](../processors/GOLD_JOB_SPEC.md#stored-results) jobs; they hold counts and rule names, never rows. A gold job
rejects no row: its page shows how many rows were checked, and whether the job was stopped.
A table without rules, such as a raw one, says under **Checks** that nothing checks it, with or
without the lake.

A live table has checks when [quality/](../quality/README.md) names it. They run each night beside the change stream, so its page
never says that a run was stopped: it says that the last check found an error. A warning is yellow, with its number and the reason that
somebody wrote down, and does not count as trouble. When the last check is older than a day, the page says how old it is. Without a result in 14 days,
for example because the pipeline is switched off, the checks stay grey. When a file of `quality/` has a mistake, the page says that the
checks could not be read, and Home names the file.

Settings and key are those of the lake; `PORTAL_QUALITY_URI` points somewhere else than
`<PORTAL_LAKE_URI>/quality`, which has a folder per layer, and `live`. Rights: list the bucket and get `quality/*`. To try it, use
the commands above and open a silver or gold table: **Checks** has the result of each rule and the 14 days.

### Lineage

One table says per column where it comes from and how it was changed, and which columns only decide which rows
are there. Lineage follows one column back to the company system. The answers are those of
[stack-lineage](../lineage/README.md), which the server uses as a library. It reads files of this repository, so
it is always on, without settings. With the lake connected it can say a little more (below).

| Tables | Followed with |
|---|---|
| raw, clean and ready, made by a pipeline | the pipeline files and the SQL of gold |
| clean and live (CDC) | the jobs of the [cdc-applier chart](../k8s/charts/cdc-applier/values.yaml), and the connectors that the [kafka chart](../k8s/charts/kafka/values.yaml) installs |

Many jobs copy every column without naming one. Which columns a table has then comes from its
[definition](../analytics/README.md), which must have all of them, or from the lake, when it is connected. If a
definition is wrong, the answer can be too; a job reports each night
[where the lake differs](../analytics/README.md#columns-that-nobody-described).

What nobody can tell is said, with the reason: "We cannot tell, because ..." at a column, and "Not every column is
listed, because ..." at a table. That is so for a live table that nobody described, as long as the lake is not
connected. The columns of the database are not used in their place: a new column arrives in a live table with the
first change of a row, and one that was removed from the database stays there. The page never says that nothing
uses a column when such a table may.

**Dashboards.** Below the way of a column are the cards of the [dashboards](../analytics/README.md#dashboards) that
show it, or a value that changes with it, and those where it only decides which rows or values count. Only the
dashboards in Git are known, not what people make in Metabase itself. A card that cannot be followed is named under
"We cannot tell whether these use it".

**APIs for programs.** Each file of [analytics/apis](../api/README.md#an-api-is-one-file) has a page: what it gives, its owner, its versions, whether it is
stopped or ends, and an example to copy. Home, the search and the page of its table lead to it, and lineage names the APIs that need a
column. Somebody sees an API when they may see its table. The portal does not ask the API whether it runs. With [a copy in Git](#requests-as-branches),
*Give data to an app* asks for a new one. Nobody can ask for access: there are no [keys](../docs/detailed-todo/data-api.md#keys).

**Numbers with one meaning.** The page of a gold table lists its [shared numbers](../analytics/README.md#metrics-one-definition-for-each-number):
what each one means, its unit, its owner, the columns to split it by, and the text of the rule behind it. They come from
`analytics/metrics`, so this works without any tool. To get its value, choose it in "Ask this table". When a file there cannot be read, the page
says that a number may be missing, and the home page names the file.

**Text or not.** Some steps, such as "empty text becomes no value", change only text, and the job does not say which
columns are text. Without the [lake](#lake) the page then says "maybe changed: if it is text". With it, the types of the
raw table decide, as long as the clean table was made from the load that the raw table holds now (the time of the load is
in both). Between a new load and the next run of the clean table, "if it is text" is back.

**Run records.** `_record_hash` is made from every column, and the files do not always name them all: bronze copies the products whole. With the
[lake](#lake) connected, the portal then reads the [record](../processors/SILVER_JOB_SPEC.md#run-log) of the run that
wrote the table, and says that the answer comes from the last run and when that run ended. It is no answer when the
job file was changed after that run, when the run left no record, or when the record cannot be read: the column stays
"We cannot tell", with that reason. Only column names and the time are shown, nothing else of the record. The key needs
`_runs/silver/*`, and only the tables of silver jobs are asked about.

To try it: `make -C portal serve`, open Lineage, choose Daily sales and the column Gross amount. The card
*Average order value* shows it.

### Prometheus

Home shows the alerts that fire, in plain words: what it means for the data, since when, what a person can do,
and the steps of the [runbook](../k8s/charts/observability/RUNBOOK.md). Below them, how far each live table is
behind. A table shows an alert only when the labels of the alert name it (its pipeline, or the applier, table
or connector of a live table); every other alert is on Home only. What Prometheus has no rule or no data for is
written as unknown: no alert about it says nothing. Alerts that are silenced in Alertmanager still show, because
Prometheus does not know about silences.

| Setting | |
|---|---|
| `PORTAL_PROMETHEUS_URL` | address of Prometheus. Without it: not connected |
| `PORTAL_PROMETHEUS_GRAFANA_URL` | optional: address of Grafana for the person's browser. Then the page links to it |

Rights: the portal only sends `GET` to `/api/v1/rules` and `/api/v1/query`. Prometheus has no users, so whoever
reaches it can read it; the [chart](../k8s/charts/observability/README.md) does not switch on the admin API, so
nothing can be deleted through it.

On a laptop with the platform on kind and the observability chart installed:

```bash
kubectl -n observability port-forward svc/observability-prometheus 9090 &
PORTAL_PROMETHEUS_URL=http://localhost:9090 make -C portal serve
```

### Metabase

The page of a table lists the dashboards that read it, and each one opens in Metabase. The names come from the
files of [analytics/dashboards](../analytics/dashboards/), so they show without Metabase. The link is found by the
name of the dashboard in the collection *From Git*: its id differs from one Metabase to another, so nothing is
written down. A dashboard that Metabase does not have there is shown without a link, and no link is ever made up.
Home and Create do not show dashboards: there is no sample for them.

| Setting | |
|---|---|
| `PORTAL_METABASE_URL` | address of Metabase that the server uses. Without it: not connected |
| `PORTAL_METABASE_BROWSER_URL` | optional: address of Metabase for the person's browser. Default: the same as the one above |
| `PORTAL_METABASE_API_KEY` | an API key of a group that may only view the collection *From Git* |

Rights: the portal only sends `GET /api/search`. The key needs a group that can only view *From Git*. A new
Metabase lets the group *All Users* change everything, and every user is in it, so first set *All Users* to
*View* on *From Git*, then give the group *View* on it, and create the API key for that group. The integration test
checks that such a key reads a dashboard and cannot rename one.

On a laptop with the platform on kind and the Metabase chart installed:

```bash
kubectl -n bi port-forward svc/metabase 3000:80 &
PORTAL_METABASE_URL=http://localhost:3000 PORTAL_METABASE_API_KEY=<the key> make -C portal serve
```

### Trino

A gold table has "Ask this table": choose numbers, splits and filters, and Trino answers from the real files.
**Explain** goes from one number to the rows of the table it was added up from, and says what the number is made of
(net = gross - discount - refund) when the SQL of the table proves it and the numbers fit.

- Only numbers that may be added up are offered. The server follows the SQL of the table back to its `sum` and `count`;
  an average is not one of them. Money needs a split by currency, or one currency.
- A [shared number](../analytics/README.md#metrics-one-definition-for-each-number), such as the share on time, is chosen by its title. Its formula comes from
  its file, and runs only when `analytics/tools/check_metrics.py` finds no mistake there; otherwise the page says why. It can be split and filtered only by the columns of
  its `split_by`. **Explain** shows its parts, and says so when they do not give the number. Without anything to divide by it is "No value", not 0%.
- The browser sends the choice, never SQL. The server makes the query from names that are in the catalog.
- The rows behind a gold row are in the clean tables. Those with personal columns, such as the orders, are not in Trino
  ([decided](../docs/CHECKLIST.md#decisions)), so *Explain* stops at the gold table.
- "Combine tables" shows the first 20 rows of the new table while somebody still chooses: `POST /api/query_engine/try` runs the query that
  the new pipeline would run. When this needs a table with personal columns, the page names the table and nothing is read. The page needs a
  [place for requests](#requests-as-branches) too; without one it shows the sample.

| Setting | |
|---|---|
| `PORTAL_TRINO_URL` | address of Trino. Without it: not connected |

Rights: the user `portal` of the [chart](../k8s/charts/trino/README.md#who-may-do-what) reads gold and the clean tables without personal columns, and nothing
else.
Trino stops its queries after 30 seconds or 100 MB, and runs three at the same time. The server shows at most 1,000
rows of a result and 50 rows behind a number, and stops the query when the person leaves or changes the question.

On a laptop with the platform on kind, the trino chart installed and one finished run of `commerce__lake_daily`:

```bash
kubectl -n bi port-forward svc/trino 8080 &
PORTAL_TRINO_URL=http://localhost:8080 make -C portal serve
```

### DuckDB

The same questions on a computer without Trino. DuckDB runs inside the server and reads the gold and clean files of the
[lake](#lake), with its settings and its key. Choose one of the two: with both, the server does not start.

| Setting | |
|---|---|
| `PORTAL_DUCKDB` | `yes`. It needs `PORTAL_LAKE_URI` |

A query sees gold and clean tables and nothing else: no other file, no network, and no memory above 512 MB. The server stops
it after 35 seconds, or when the person leaves. For more people than a few, use Trino: DuckDB takes the memory and the
processor of the server itself.

```bash
export PORTAL_LAKE_URI=s3://lake PORTAL_LAKE_ENDPOINT=http://localhost:9000
export PORTAL_LAKE_ACCESS_KEY=lake-reader PORTAL_LAKE_SECRET_KEY=minioadmin-dev-only
PORTAL_DUCKDB=yes make -C portal serve
```

### Airflow

One table shows the last run of the pipeline that makes it: when it started, how long it took, and whether the step
of this table succeeded, runs, failed, waits to try again, or was not made because a step before it failed. Home
shows the pipelines that failed, run now or did not start on time, and those that are switched off. The alarms of
Prometheus say that something is wrong; this part says which step, and which tables were not made. All times are UTC.
A run says nothing about the age of the data: that comes from the lake. A live (CDC) table has no pipeline in
Airflow, and the page says so.

| Setting | |
|---|---|
| `PORTAL_AIRFLOW_URL` | address of the webserver. Without it: not connected |
| `PORTAL_AIRFLOW_USER` | default `portal` |
| `PORTAL_AIRFLOW_PASSWORD` | password of that user, from the Secret `airflow-portal-reader` |

Rights: the user reads DAGs, runs and task instances, and cannot start or change anything. The
[airflow chart](../k8s/charts/airflow/README.md#the-user-of-the-data-portal) makes it, and says what else changes when
it is switched on. A visit makes a few requests, for a limited number of pipelines and seconds.

On a laptop with the platform on kind:

```bash
kubectl -n airflow port-forward svc/airflow-webserver 8080:8080 &
export PORTAL_AIRFLOW_URL=http://localhost:8080
export PORTAL_AIRFLOW_PASSWORD="$(kubectl -n airflow get secret airflow-portal-reader -o jsonpath='{.data.password}' | base64 -d)"
make -C portal serve
```

### Requests as branches

With this connection three forms are real. A person chooses, sees the exact files that will be made, and sends them:

```mermaid
flowchart LR
    F["the form"] -->|"what a person chose"| M["portal/server<br/>makes the files"]
    M --> C["the checkers of<br/>airflow/ and analytics/"]
    C -->|"no mistake"| B["branch portal/&lt;id&gt;<br/>in the local copy"]
    B -->|"a person reviews<br/>and merges"| P["Airflow runs it"]
```

| Form | Makes |
|---|---|
| Bring data in | a pipeline with a raw and a clean step, and the description of the clean table |
| Combine tables | a pipeline with one gold step, which runs when all its clean tables are new, and its description. The [business rules](../docs/business-rules.md) are not in it, and the reviewer is told so |
| Give data to an app | the [file of an API](../api/README.md#an-api-is-one-file), version 1, with shared numbers of one gold table. The domain is that of the table. It says to the person and to the reviewer when an answer can be as fine as one order |

| Setting | |
|---|---|
| `PORTAL_GIT` | `yes`: the portal may make branches in the copy that it reads (`PORTAL_REPOSITORY`). Without it: not connected |

"Bring data in" also needs the [source databases](#source-databases), which say what the table looks like now.

```bash
PORTAL_GIT=yes make -C portal serve
git log --oneline main..portal/bring-in-commerce-addresses   # what somebody asked for
git diff main...portal/bring-in-commerce-addresses           # look at it, then merge it or delete the branch
```

What it does and does not do:

- **It only adds files, on a new branch.** The files that you are editing, your index, `main` and every other branch stay as
  they are. It pushes nothing, and tells nobody.
- **It starts from the last commit** of the branch that is checked out. What is not committed is not in it.
- **Nothing is sent with a mistake.** The same checkers as in CI look at the files first. They judge the form; whether the
  table is a good idea is for the person who reviews. The text of the commit says what to look at.
- **After the merge somebody switches the new pipeline on**, once: on the cluster a new pipeline is paused. An API has no pipeline: it answers
  when somebody starts [its program](../api/README.md), only on that computer.
- **Deleting the branch takes the request back.** The same table can be asked for again after that. A request counts as accepted when its files
  are on the main branch.
- **Only from this computer.** Everybody who reaches the portal can make a branch. So with a `PORTAL_HOST` that others reach
  the server does not start, and it refuses what another web page sends.

### Requests as pull requests on GitHub

The same forms, files and checks. Each request becomes a branch and a pull request, so CI runs and a person merges it there. Choose this
or `PORTAL_GIT`: with both, the server does not start. **It was only tried against a GitHub that the tests play** and, for reading, against the real one:
the first real request is [checkpoint 6](../docs/detailed-todo/portal-connections.md#checkpoints).

| Setting | |
|---|---|
| `PORTAL_GITHUB_REPOSITORY` | `<owner>/<name>`. Without it: not connected |
| `PORTAL_GITHUB_TOKEN` | a [fine-grained token](https://github.com/settings/personal-access-tokens/new) for **this repository only**: *Contents* and *Pull requests*, both *Read and write*, *Actions*, *Read-only*, and nothing else. Its owner opens the pull requests |
| `PORTAL_GITHUB_BRANCH` | optional: the main branch. Default `main` |
| `PORTAL_GITHUB_API` | optional: the address of the API of your own GitHub. Default `https://api.github.com` |

- **The token can do more than the portal does.** *Contents: write* also allows a push to `main`. The portal never does that, but whoever has
  the token can, until [the rules for `main`](../ci/README.md) are on. Give it an end date, and never write it in a file of this repository.
- **It starts from `main` on GitHub**, not from your copy. The pages still show the tables of your copy: `git pull` shows what was merged.
- **It leaves nothing half done.** When GitHub refuses the pull request, the branch goes away again.
- **Requests says how far each one is**: checks are running, a check failed, waits for a person, in the platform, or refused. *Look again* asks
  once more. These are the checks of GitHub Actions; without the right *Actions* they are not shown, and everything else works.
- **The list has the newest 30 requests** among the last 100 pull requests of the repository. A pull request from a copy (fork) is never in it.
- To take a request back, close its pull request. To ask for the same table again, delete the branch too.

### Signing in

With [OpenID Connect](https://openid.net/developers/how-connect-works/), the standard that Google, Microsoft, Keycloak and most
others speak, a person signs in at the provider and the portal shows their name. **Alone it protects no table:** "I am a" stays a free
choice, everybody sees the same, and the page says so. Only with a database are there [roles](#people-and-roles), and then nobody sees a
table without one. In both cases the server answers only on its own computer.

| Setting | |
|---|---|
| `PORTAL_SIGN_IN_ISSUER` | address of the provider, exactly as it names itself. It must start with `https://`, or be on this computer |
| `PORTAL_SIGN_IN_CLIENT_ID` | how the provider knows the portal |
| `PORTAL_SIGN_IN_CLIENT_SECRET` | its password there. Only in the environment, never in a file of this repository |
| `PORTAL_SIGN_IN_ADDRESS` | the address of the portal in the browser, such as `http://localhost:8100` |

Register `<PORTAL_SIGN_IN_ADDRESS>/api/sign_in/return` with the provider as the only address to return to. Without these settings there
is no sign-in; with some of them, or an unknown name that starts with `PORTAL_SIGN_IN_`, the server does not start.

- **What is kept:** the id and the name of the person, in the memory of the server, for at most eight hours; with a [database](#people-and-roles) also there. No e-mail address is asked
  for, and the tokens of the provider are dropped at once. A restart signs everybody out.
- **Signing out** ends the session of the portal, not the one at the provider: the next time a person may come in without a password.
- **When the provider is away,** signing in fails with a sentence, and the rest of the portal works.
- **Not solved:** browsers send the cookies of `localhost` to every port. Another program on the same computer sees the cookie of the
  portal when somebody opens a path below `/api` there.

It was tried with Keycloak only, which plays the company in the test. Keycloak is not part of the platform.

### People and roles

With a database of its own, the portal remembers who signed in and which role they have. A click on the own name opens the page: the own id
and roles for everybody, and for an admin also who has which role, who waits for one, and the buttons to give a role, take it away and say that
somebody left. The server still answers only on its own computer.

**Nobody except the owner signs in to a portal with a database until two [decisions](../docs/CHECKLIST.md#decisions) are built:** everybody
with a role sees who has which role, and the name of somebody who left goes after 90 days.

| Setting | |
|---|---|
| `PORTAL_DATABASE` | address without a password, such as `postgresql://localhost:5432/portal`. On another computer it needs `sslmode=verify-full`. [How to make it](database/README.md#make-the-database) |
| `PORTAL_DATABASE_PASSWORD` | the password of `portal_app`. The one of `portal_owner` is not for the server |
| `PORTAL_FIRST_ADMIN` | the id of one person, who reads it on that page. They become admin when they sign in while nobody is admin; later the setting does nothing |

It needs the sign-in too: without it, or with half of the settings, the server does not start. Without a database everything is open, as before.

| Role, in one domain or in all | May |
|---|---|
| nobody signed in, or no role | see no table. The page asks them to sign in, or shows their id for the admin |
| `reader`, `approver` | see the tables of the domain, their rows and their numbers |
| `builder` | the same, see the source databases, try a new table, and send requests for the domain |
| `admin`, always in all domains | give and take roles. **No table:** for that they need another role, which stays in the list |

- **The domain** is the folder of the table in the lake: `sales` for `silver/sales/orders`.
- **What somebody may not see is said, without a name:** "It is also made from something that you may not see". Its SQL is then left out.
  Asking for the rows of a hidden table gives the same answer as for one that does not exist.
- **Not hidden:** the name of the pipeline and the file that make a visible table, and all words of the list of terms.

- **What is kept:** the id and the name, also after a restart. No e-mail address. The page says so before somebody signs in.
- **A role that is taken away** does not count at the next request. Somebody who left is out at once, and cannot sign in again.
- **A role is ended, never deleted**, so an admin who gives themselves a role stays visible. The last admin cannot end their own.
- **When the database is away**, signing in fails with a sentence, and so does everything else that needs a role: closed, never open. When its tables are older or
  newer than the portal, the server does not start.

### What a request cannot do yet

A request cannot hide a part of a value (no engine can mask), send a CSV file, or bring in a table of a database
that no pipeline reads yet, because the portal takes the way to a database from a pipeline that uses it. It cannot change an API that is there:
a second version, a last day or a stop is [a change by hand](../api/README.md).

## The screens

| Screen | What a person does there |
|---|---|
| Home | search in their own words, choose a task, see what is late, stopped or broken |
| Data | find a table by name, meaning, column or subject |
| One table | meaning, owner, freshness, checks, a look at the rows, **Explain**: the rows behind one number |
| Create: bring data in | choose a table, decide about personal data, choose rules, time and owner, see the files, send |
| Create: combine tables | choose numbers, splits and filters, see the SQL, send. In the sample the result and a chart change too |
| Create: give data to an app | choose fields and filters, try the answer, copy the call |
| Create: ask for missing data | say what is needed; the page shows what we may have already |
| Lineage | follow a table or one column from the system to the app |
| Requests | each request, its branch and files, and whether somebody merged it |
| Help | short guides, and the words that everybody uses in the same way |

"I am a" at the top changes the order and the detail: a business user starts with gold tables, an
analyst also sees clean tables and SQL, a data scientist also raw tables and Python.

## Rules in the design

- **A number is never counted twice.** When tables are combined, only ways that give at most one row
  are offered: an order leads to one customer, but not the other way round.
- **Personal data needs a decision.** A pipeline does not go on before a person said for each
  column that sounds personal whether it is, and whether it is kept or left out. Gold tables and APIs do not offer personal columns.
- **Nothing is live before the owner agrees.** Each form ends in a request.
- **A warning travels.** A gold table says when a table before it is late, has bad rows, or had its last run stopped.

## From the analysis to the screens

"Screen" means that a person can see and use it here. B1 to B6 and G7 are real, once their tool is connected. So are
the numbers of a gold table (part of E1), the links to dashboards (E2) and the list of source tables in the template
(part of C1). B3 goes down to the rows of gold, not yet to the clean rows behind them. C1, C2 and D2 are real with [a copy in Git](#requests-as-branches). The others work with sample data.

| Part of [self-service.md](../docs/detailed-todo/self-service.md) | Has a screen | Has no screen yet |
|---|---|---|
| A. People and access | A1 sign-in, only the name, A2 the three kinds of user (it changes the view, not the rights), A5 ask for access that ends by itself | A3 and A4 rights per domain, column and row, A6 audit, A7 HTTPS |
| B. Find it and trust it | B1 catalog, B2 meaning, owner and columns per table, B3 lineage by column and rows behind a number, B4 checks of the last 14 days, B5 marks, B6 business terms | – |
| C. Bring data in | C1 template, C2 shared rules, C3 and C4 only as a request for a new source, C7 a file (CSV) | C5 read only what changed, C6 a source column that changes |
| D. Build something with it | D1 gold tables, D2 a new gold table without an engineer | D3 own copy to try, D4 load past days again, D5 notebooks |
| E. Use it | E1 ask a gold table, and the SQL to copy, E2 the dashboards of a table, E3 shared numbers, E4 data API | E5 exports, E6 questions in plain language |
| F. Keep a mistake small | F4 checks on each request, F5 the owner decides (played by the visitor), F6 personal data marked and masked | F1 limits, F2 cost, F3 limit per query, F7 delete one person, F8 how long data is kept |
| G. Keep it running | G3 who takes care of a problem, G4 the time a table is promised for, G7 what is late or broken | G1, G2, G5, G6, G8 are not screens of this portal |
| H. Help people use it | H1 guides, H3 a front page | H2 demo, H4 a place to ask, H5 measure use |
| I. Only if we sell it | – | all: the owner has not decided to sell it |

## What comes next

[The list](../docs/detailed-todo/portal-connections.md) has the connections and their order.

## Deployment requirements

None yet: no image. The keys of a tool come from the environment. It must not be reachable by others before it checks the role of the person who asks.
