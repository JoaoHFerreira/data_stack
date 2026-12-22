# Self-service: a plan to decide, one task at a time

**Status: proposals. No task here is started before the owner says yes.** Every folder was used as two
people would use it: a person who needs data, and an AI assistant that has to change something. Each
problem below was seen in the code or by running the command that is shown.

## How to use this page

1. Go from top to bottom. One card is one decision and takes about two minutes.
2. Read **Today** and **After**. Unsure? Do **Try it yourself**. On a phone, skip that part, or ask Claude:
   "show me the Try it yourself of T5".
3. Answer the questions in **How to judge**, then choose **yes**, **later** or **no**.
4. Write it in the last column of the table, or tell Claude: "T1 yes, T2 later, T3 no".
5. To start a task, give Claude the sentence at the end of its card. One session and one branch per task.

Before you try the commands: be in the main folder of the repository, on Linux or a Mac, with no unsaved work,
because some end by restoring a file. Some cards use the portal: run `make -C portal serve`
([what it needs](../portal/README.md#run-it)), open <http://localhost:8100>, and stop it with Ctrl-C.

The portal reads the lake, the check results, the alerts and the source databases now, when they are connected. Without
settings it shows only the files, and that is enough for the cards here. **If a Try no longer shows the problem,
somebody solved it: answer no.** Finished work to look at is in the [second half](#review-what-was-built-in-this-run).

## All tasks

Effort: **S** one pull request, **M** two to four, **L** more, or a design first. The model is a tier of the
[gap-analysis skill](../.claude/skills/gap-analysis/SKILL.md); effort and tier are judgments, not measurements.

| # | Task | Helps | Effort | Model | Needs first | Your decision |
|---|---|---|---|---|---|---|
| | **Quick wins** | | | | | |
| [T1](#t1-a-misspelled-name-is-an-error) | A misspelled name is an error | LLM | S | `haiku` | – | |
| [T2](#t2-search-understands-everyday-words) | Search understands everyday words | user | S | `sonnet` | – | |
| [T3](#t3-a-question-that-reaches-a-person) | A question that reaches a person | user | S | `haiku` | – | |
| [T4](#t4-say-when-nothing-checks-a-table) | Say when nothing checks a table | user | S | `haiku` | – | |
| [T5](#t5-a-mistake-in-a-table-description-is-found-at-once) | A mistake in a table description is found at once | both | S | `sonnet` | – | |
| [T6](#t6-an-owner-you-can-reach) | An owner you can reach | user | S | `sonnet` | T5 | |
| [T7](#t7-the-first-pages-tell-the-truth) | The first pages tell the truth | LLM | S | `haiku` | – | |
| | **What other tasks need** | | | | | |
| [T8](#t8-one-command-checks-a-pipeline) | One command checks a pipeline | both | M | `sonnet` | – | |
| [T9](#t9-describe-the-live-tables) | Describe the live tables, and say which one to use | user | M | `sonnet` | T5 | |
| [T10](#t10-one-recipe-per-common-job) | One recipe per common job | both | M | `sonnet` | T8 | |
| [T11](#t11-lineage-answers-that-a-program-can-read) | Lineage answers that a program can read | LLM | S | `sonnet` | O26 | |
| [T12](#t12-guides-that-work-on-the-real-tables) | Guides that work on the real tables | user | S | `sonnet` | T2, portal steps 5 and 8 | |
| | **Large** | | | | | |
| [T13](#t13-a-schema-for-each-kind-of-file) | A schema for each kind of file | both | M | `opus` | T8 | |
| [T14](#t14-a-catalog-that-an-assistant-can-ask) | A catalog that an assistant can ask | LLM | M | `opus` | portal steps 5 and 8 | |
| [T15](#t15-a-small-practice-lake) | A small practice lake, without Docker | both | L | `opus` | – | |

**No time?** Say yes to T1, T5 and T8. They are the base for the others, and nothing that people see changes.

---

## Quick wins

### T1: A misspelled name is an error

*Work with an LLM*

**Today.** `make` skips a component that it does not know, and then reports success. An assistant with a typo
reports "all checks pass", although nothing ran. Evidence: the loop in the root [Makefile](../Makefile).

**After.** `make lint COMPONENTS=airfow` stops: `airfow is not a component. Did you mean airflow?`

**Try it yourself.**

```bash
make lint COMPONENTS=airfow
```

You see `skipped`, and then `== lint ok: airfow`.

**How to judge.**
- Would you believe the word "ok" in a report?
- Should a check that did not run count as passed?

**Done when.** An unknown name fails with a non-zero exit code and names the nearest component. Every registered name
and every registered folder still works. A test covers both.

**Decide.** *Yes* (recommended): reports become reliable. *Later*: read reports with care. *No*: it stays as it is.

**How to start it.** "Do task T1 of docs/self-service-plan.md."

### T2: Search understands everyday words

*Find*

**Today.** The search box of the portal suggests "late deliveries", and those words find nothing. Every word
must be written in the description exactly as typed. `revenue` and `best products` find nothing either. Evidence:
`searchTables` in [Data.tsx](../portal/src/pages/Data.tsx).

**After.** A short list of words that mean the same, in Git, that anybody can extend. "late deliveries" finds
*Delivery performance*; "revenue" finds *Daily sales*. Plurals work too.

**Try it yourself.** In the portal, search for `late deliveries`, then `revenue`, then `best products`. Each time you
see "0 tables" and "Nothing found".

**How to judge.**
- Would a colleague try a second word, or give up?
- Can you name five words that your company uses for "sales"? They belong in the list.

**Done when.** A test runs a list of real questions against the real tables, and each one finds the expected table
first. The words that the page itself suggests are in that list.

**Decide.** *Yes* (recommended): people find tables in their own words. *Later*: after the first real user has tried
it. *No*: people must know the names.

**How to start it.** "Do task T2 of docs/self-service-plan.md. These words mean the same for us: ..."

### T3: A question that reaches a person

*Ask*

**Today.** The portal has a form to ask for missing data, but nobody receives it. GitHub does work today, but
its two [forms](../.github/ISSUE_TEMPLATE/feature_request.yml) ask which component changes. A
business user cannot answer that.

**After.** Two more GitHub forms in plain words: "I need data" and "This number looks wrong". The portal links
to them until its own requests are connected ([step 10](detailed-todo/portal-connections.md#the-list)).

**Try it yourself.** In the portal: *Create*, then *Ask for missing data*. The top says that nobody receives
what you send. Then open [New issue](https://github.com/JoaoHFerreira/data_stack/issues/new/choose) and
imagine that you only want to report a wrong number.

**How to judge.**
- Could somebody from sales fill in the form without help?
- Will you read these questions?
- The repository is public, so everybody can read a question. Is that acceptable?

**Done when.** Both forms work on a phone, use no technical word, and warn against personal data. The portal
opens the right one, with the name of the table already filled in.

**Decide.** *Yes* (recommended if you will read them): questions arrive. *Later*: wait for step 10. *No*:
people keep asking in person.

**How to start it.** "Do task T3 of docs/self-service-plan.md."

### T4: Say when nothing checks a table

*Trust*

**Today.** The portal calls all clean tables "checked, without repeats". For the live tables that is not true: no
rule checks them (O17), and *Shipment events (live)* keeps its repeats
([what is in each layer](../processors/README.md#what-is-in-each-layer)). When a table has no checks, the
page leaves the part *Checks* out and says nothing. That is still so with the lake connected: the server knows that a live table has
no results, but the page does not show it.

**After.** The page says: "Nothing checks this table yet. It shows what the source system holds." The word
"checked" is only used for tables that have checks.

**Try it yourself.** In the portal, on *Home*, read the line below *Clean*. Then choose *Customers (live)* there and
look for *Checks*. It is missing, without a word.

**How to judge.**
- Would you use a number differently if you knew that nothing had checked it?
- Is silence worse than bad news here?

**Done when.** Every table that has no rules says so, tested with a live table and a raw one. No page calls such a
table checked.

**Decide.** *Yes* (recommended): the page no longer promises too much. *Later*: together with the checks of O17.
*No*: people find out by themselves.

**How to start it.** "Do task T4 of docs/self-service-plan.md."

### T5: A mistake in a table description is found at once

*Build*

**Today.** Each table has a small file with its columns, their meaning and its owner. An impossible type or an unknown
owner in a silver table passes the quick tests of the folder and of the portal, and people then see it. A
wrong type should be found later, by the test on a whole cluster in CI; nothing checks an owner. Evidence:
[what checks these files](../analytics/README.md#what-keeps-them-true).

**After.** One quick command answers in one line:
`silver/commerce/orders.yaml: column order_number: type "strng" is not known, did you mean varchar?`

**Try it yourself.** The second line puts two mistakes into a file; the last one takes them out again.

```bash
F=analytics/tables/silver/commerce/orders.yaml
perl -0pi -e 's/type: varchar/type: strng/; s/owner: data-team/owner: dta-team/' $F
make -C analytics test-unit
git checkout $F
```

You see `passed`, although the file is wrong.

**How to judge.**
- Should a mistake be found in seconds instead of after the tests on a cluster?
- Will people who are not engineers edit these files?

**Done when.** Unknown keys, unknown types, a missing meaning, and a key column that does not exist each give one
line with the file and the column. It takes a few seconds, runs in CI, and has a `--json` output.

**Decide.** *Yes* (recommended): T6, T9 and T14 need correct files. *Later*: mistakes are found late.
*No*: the same.

**How to start it.** "Do task T5 of docs/self-service-plan.md."

### T6: An owner you can reach

*Trust*

**Today.** Every described table belongs to `data-team`, and no file says who that is. The portal tells people to ask
the owner before they use a number, but not how.

**After.** One small file lists the teams, each with a name in plain words and one way to reach it. The portal shows
"Data team, ask in ...". A table with a team that is not in the list is refused.

**Try it yourself.**

```bash
grep -rh "^owner:" analytics/tables | sort | uniq -c
```

You see one owner for every table. In the portal, open *Daily sales*: the owner is there, but you cannot reach it.

**How to judge.**
- Do you know which address belongs there? A shared one is better than a person's own: the repository is public.
- Will alerts go to the same people? Then this file serves both
  ([question 4](QUESTIONS.md#needs-some-thought)).

**Done when.** Each owner in the table files and pipelines is in the list, checked by T5. The portal shows the way to
reach it. No private address or phone number is in Git.

**Decide.** *Yes*: tell Claude the address too. *Later* (recommended while you are the only owner): do it before a
second person uses the portal. *No*: the name stays without a meaning.

**How to start it.** "Do task T6 of docs/self-service-plan.md. The data team is reached at ..."

### T7: The first pages tell the truth

*Work with an LLM*

**Today.** [llms.txt](../llms.txt) is made for an assistant that reads one file, but it does not name the folders for
the portal, lineage or the table descriptions. The [demo page](demo.md#what-is-not-shown-yet) says that there
is no query engine, although Trino is in the repository. The
[self-service analysis](detailed-todo/self-service.md#can-people-serve-themselves-today) still says that there is
no catalog.

**After.** The three pages describe what exists. A check fails when a component is missing from `llms.txt`, so it
does not happen again.

**Try it yourself.**

```bash
grep -cE "portal|lineage|analytics" llms.txt
grep -n "no query engine" docs/demo.md
```

The first answer is `0`: not one mention. The second finds the old sentence.

**How to judge.**
- Would an assistant that reads only `llms.txt` know that table descriptions exist?
- Is a wrong page worse than a missing page?

**Done when.** Each component of `ci/components.toml` is in `llms.txt`, directly or through its group, and
`make check-docs` fails without it. The two other pages match the repository.

**Decide.** *Yes* (recommended): cheap, and each session starts better. *Later*: after the dashboard work, which may
also edit the demo page. *No*: assistants keep searching.

**How to start it.** "Do task T7 of docs/self-service-plan.md."

---

## What other tasks need

### T8: One command checks a pipeline

*Build*

**Today.** The quick pipeline test looks at the structure of a file, hardly at the jobs in it. We wrote a pipeline for a
new domain with a wrong image name, a wrong service account, a password in the text and misspelled settings: it
passed. CI, which has Airflow, should refuse a misspelled Airflow setting, but not the mistakes inside a job (read in the
code, not tried). Those appear when a container starts. The processors have good messages for them, but nothing asks them
in time. Evidence: [config.py](../airflow/dags/dag_factory/config.py).

**After.** One command, for one file, in a few seconds:

```text
lake_daily.yaml, task bronze_products: target.mode "overwite" is not known. Use overwrite, append or error_if_exists.
```

**Try it yourself.** The second line puts one mistake into the pipeline; the last one takes it out.

```bash
F=airflow/dags/domains/commerce/lake_daily.yaml
perl -0pi -e 's/"mode": "overwrite"/"mode": "overwite"/' $F
make -C airflow test-unit
git checkout $F
```

You see `passed`. At night, the first job of this pipeline would refuse to start.

**How to judge.**
- Should the person who writes the file see the mistake, or the person who looks in the morning?
- Will an assistant write pipelines for you? Then this is its most useful tool.

**Done when.** The command reads each job with the processor's own rules, so there is no second copy of them. It checks
image names, service accounts and passwords for every domain, not only `commerce`. Seven different mistakes each
give one line. It has `--json` and runs in CI.

**Decide.** *Yes* (recommended): T10, T13 and the portal's forms (steps 11 and 12) can use it. *Later*: before step 11
at the latest. *No*: mistakes appear when the pipeline runs.

**How to start it.** "Do task T8 of docs/self-service-plan.md."

### T9: Describe the live tables

*Find and trust*

**Today.** The tables that follow each change in the source (CDC) have no meaning and no owner in the portal. With the
lake connected their columns appear, but no rows, because nobody has written down which columns are personal.
*Customers* exists only as such a table: it holds e-mail addresses and tax numbers, and the page does not say that
this is personal data. There is also *Orders* and *Orders (live)*, without a word about which to use.

**After.** The live tables have a description file like the others, personal columns marked. Where two tables look the
same, both say when to use which: "For reports, use *Orders*. For the state of this minute, use *Orders (live)*."

**Try it yourself.** In the portal, choose *Data analyst* at the top, then *Data*, and search for `orders`. Then open
*Customers (live)*: "Nobody has written down yet what this table and its columns mean."

**How to judge.**
- Do you know which *Orders* you would use for a report?
- Should the page of a table with personal data say so?

**Done when.** Each live table has a file that passes T5. A test compares its columns with the source tables of the
simulator, and fails when a column that sounds personal is not marked. Two tables from the same source name each other.

**Decide.** *Yes* (recommended): the portal can then show rows of the live tables, without the personal columns.
*Later*: the live tables stay unclear. *No*: hide them from business users instead.

**How to start it.** "Do task T9 of docs/self-service-plan.md."

### T10: One recipe per common job

*Build, and work with an LLM*

**Today.** To add one table, the rules send an assistant to about nine documents, as long as a short book. Nothing lists
the files that must change. We tried it: one more table in the pipeline breaks tests in four folders (`tests`, `portal`,
`lineage`, `e2e`), some only because they count the tables. The
[guide](../airflow/DAG_DEVELOPMENT_GUIDE.md) also uses other secret names than the
[contract](../k8s/RUNTIME_CONTRACT.md#11-example-pipeline-task).

**After.** One page per job, short enough for one screen: *add a table*, *add a gold table*, *add a quality
rule*, *change what a column means*. Each names the files, one example to copy, and the command that proves it. Claude
finds the same pages as skills.

**Try it yourself.**

```bash
wc -w AGENTS.md docs/architecture.md docs/component-contract.md k8s/RUNTIME_CONTRACT.md \
  airflow/README.md airflow/AGENTS.md processors/BRONZE_JOB_SPEC.md processors/SILVER_JOB_SPEC.md analytics/README.md
```

The last line is the number of words to read before the first change.

**How to judge.**
- Could a new colleague add a table with one page?
- Which job do you ask for most often? It should be the first recipe.

**Done when.** A new session with only the recipe adds a table, and all quick tests pass at the first try. Tests that count
tables compare with the pipeline instead. The guide uses the names of the contract. The old text is replaced by
links, not repeated.

**Decide.** *Yes* (recommended): each later request becomes faster and cheaper. *Later*: after T8, which the recipes
use. *No*: every session starts from zero.

**How to start it.** "Do task T10 of docs/self-service-plan.md. Start with: add a table."

### T11: Lineage answers that a program can read

*Trust, and work with an LLM*

**Today.** The [lineage tool](../lineage/README.md) answers well, but in text for people. A misspelled column gets
"unknown", as if the answer could not be known. A misspelled table gets one very long line with every table.

**After.** `--json` gives the same answer as data. A wrong name gets: `gran_total is not a column that this job names. Did
you mean grand_total?`

**Try it yourself.**

```bash
cd lineage
uv run stack-lineage columns silver.commerce.orders gran_total --pipeline ../airflow/dags/domains/commerce/lake_daily.yaml
cd ..
```

You see `unknown`, and not that the name is wrong.

**How to judge.**
- Will an assistant use this tool? It needs data, not text. The portal already uses the code behind it.
- Is "unknown" the right word for a typo?

**Done when.** `columns` and `row` have `--json`, with a described and tested format. "Unknown" stays the answer when
something cannot be proved. A name that is nearly right gets a suggestion, and still never a guess.

**Decide.** *Yes*: T14 can use it. *Later* (recommended): after O26, which changes the same tool. *No*: people read the
text.

**How to start it.** "Do task T11 of docs/self-service-plan.md."

### T12: Guides that work on the real tables

*Use*

**Today.** The page *Help* was written for the sample data. It says "Press Explain", but real tables have no
such button. *Our words* explains three rules, but not "gross", "net" or "late", which are in
[business-rules.md](business-rules.md).

**After.** Each guide works from the first step to the last on a real table. A step that is not possible yet is not
there. The words of the gold tables are explained, and an unconfirmed one says so.

**Try it yourself.** In the portal: *Help*, "I need a number for a meeting". Do the three steps with *Daily sales*. Step 3
is not possible.

**How to judge.**
- Did you reach a number that you would take into a meeting?
- Are the [proposed definitions](business-rules.md#proposed-not-confirmed-by-the-owner) right? That is
  question 10 in [QUESTIONS.md](QUESTIONS.md#needs-some-thought), and it decides what this page may say.

**Done when.** A test follows each guide on the real tables and fails when a step is not there. One person who did not build it
finishes a guide without help.

**Decide.** *Yes*: after portal steps 5 and 8. *Later* (recommended): when the first real user has a name. *No*: remove the
guides that do not work.

**How to start it.** "Do task T12 of docs/self-service-plan.md."

---

## Large

### T13: A schema for each kind of file

*Build, and work with an LLM*

**Today.** The settings of the Helm charts have a schema, a file that tells a program what is allowed. Pipelines, the
jobs of bronze, silver and gold, the CDC applier's jobs and the table descriptions have none: their rules are in long
documents and in code.

**After.** An editor completes the words while somebody types and marks a mistake in red. An assistant reads one small file
instead of a long document, and sees all mistakes together.

**Try it yourself.**

```bash
git ls-files '*.schema.json'
```

Every line is below `k8s/charts`.

**How to judge.**
- Will people or assistants write many of these files by hand?
- Or will the portal's forms write them? Then T8 alone may be enough.

**Done when.** Each kind of file has a schema. A test proves that the schema and the real reader accept and refuse the same
examples, in every engine, so the two cannot drift apart. T8 and the editors use it.

**Decide.** *Yes*: when several people write files. *Later* (recommended): see first what T8 solves. *No*: the
documents stay the only description.

**How to start it.** "Do task T13 of docs/self-service-plan.md. Show me the design before you build."

### T14: A catalog that an assistant can ask

*Work with an LLM*

**Today.** The portal's server knows all tables, meanings and rules. It gives them in one large answer only: there is no
way to search or to ask for one table, except for a few of its rows. An assistant reads everything, or searches the code.

**After.** A small read-only connection (an MCP server, which Claude can use directly) with a few questions: *search*,
*describe one table*, *where does it come from*, *what does this word mean*. You ask Claude "which table has late
deliveries, and who owns it?" and get the answer of the catalog, not a guess.

**Try it yourself.** With the portal running:

```bash
curl -s http://localhost:8100/api/catalog | wc -c
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8100/api/catalog/gold-commerce-daily-sales
```

The first number is the size of the only answer there is. The second is `404`: you cannot ask for one table.

**How to judge.**
- Do you want to ask Claude about the data, and not only about the code?
- It starts [roadmap chapter 6](ROADMAP.md#chapter-6-agents), which you wanted to discuss first. Is a read-only start fine?

**Done when.** It uses the portal's catalog, not a second copy. It gives meanings and never rows, changes nothing, and
listens only on this computer. A list of test questions gets the expected tables, and "I do not know" when there is none.

**Decide.** *Yes* (recommended after portal steps 5 and 8): the base for questions in plain language. *Later*: assistants
search the code. *No*: the portal is for people only.

**How to start it.** "Do task T14 of docs/self-service-plan.md. Show me the questions it answers before you build."

### T15: A small practice lake

*Use and build*

**Today.** The only ready way to see one row of gold is to start the whole platform, which asks for a strong computer
([what the demo needs](demo.md#what-you-need)). An analyst cannot try a query without it. An assistant in a cloud
session, where the cluster does not start, has to put databases, simulator and jobs together by hand. We did: the real
bronze and silver jobs of the nightly pipeline write into a folder without a change of their code, and the portal can read that folder.

**After.** One command writes the invented shop into files on disk, and runs the same silver and gold jobs on them,
without Docker. A second command asks a question: `SELECT ... FROM gold_commerce.daily_sales`. Nothing can break, and
deleting a folder removes it.

**Try it yourself.** Read [what the demo needs](demo.md#what-you-need). Then think of a colleague with a normal laptop who only wants
to see ten rows.

**How to judge.**
- Would you try more ideas if it took a minute?
- Is `make demo` enough, because few people will do this?

**Done when.** It works on a computer without Docker and without databases, and in a cloud session. It uses the real jobs, not
copies. Its gold numbers equal the independent calculation of the end-to-end test. The data is invented.

**Decide.** *Yes*: when an analyst or an assistant will write gold tables. *Later* (recommended): after T8, and before portal
step 11. *No*: `make demo` stays the only way.

**How to start it.** "Do task T15 of docs/self-service-plan.md. Show me the design before you build."

---

## What each folder showed

"Nothing new" means: used and read, and nothing found that is worth a task.

| Folder | For a person who needs data | For an assistant | Task |
|---|---|---|---|
| `airflow` | pipelines are for engineers | a wrong job passes the quick test; the guide and the contract use different names | T8, T10 |
| `analytics` | clear meanings; one owner without an address; the live tables are missing | mistakes in silver descriptions pass | T5, T6, T9 |
| `cdc` | nothing new | good: the applier has `--validate`, the example for T8 | – |
| `ci`, `.github` | the issue forms ask for components | good: `check_docs.py` says one problem per line | T3 |
| `docs` | written for engineers | much to read; a few old sentences | T7, T10 |
| `e2e` | nothing to use here | one more table fails here late, but with a clear message | T10 |
| `k8s` | nothing to use here | good: every chart has a schema and a README | T13 copies the idea |
| `lineage` | answers one of the best questions; for columns, the portal shows it too | no data output; a typo looks like "unknown" | T11 |
| `metabase` | empty until somebody adds a database; the dashboards of O6 change that | nothing new | – |
| `oltp_simulator` | the invented shop; nothing to do | nothing new: commands have help and `--json` | T15 reads it |
| `portal` | the best place to start, and it shows real data now; search, *Clean* and help still promise more than they do | one large answer | T2, T4, T12, T14 |
| `processors` | nothing to use here | good messages, but only when the job runs | T8, T13 |
| `scripts` | nothing to use here | nothing new after O33 | – |
| `terraform` | nothing to use here | nothing new; AWS is parked | – |
| `tests` | nothing to use here | two tests count tables and fail for a correct new one | T10 |
| `.claude` | nothing to use here | one skill; none for the daily jobs | T10 |
| `AGENTS.md`, `CLAUDE.md`, `README.md` | the README starts with technology, and the portal is far down | clear rules, much to read | T10 |
| `llms.txt` | – | some folders are missing | T7 |
| `Makefile` | – | an unknown name counts as success | T1 |

## Already planned somewhere else

These help people the most, but they have a plan already, so they have no card here.

| What | Where |
|---|---|
| Last runs, SQL, links to dashboards, and forms that send something, in the portal | [portal-connections.md](detailed-todo/portal-connections.md) |
| A new table from a short file, and shared rules | C1 and C2 in [self-service.md](detailed-todo/self-service.md#c-bring-data-in); step 4 in [data-quality.md](detailed-todo/data-quality.md#steps). **Decide it before portal step 12:** otherwise that form writes the long version |
| Checks on live tables and between tables | O17 in [GAPS.md](GAPS.md#waits-for-the-owner) |
| A new source column that nobody notices | O37 in [GAPS.md](GAPS.md#open-now) |
| Sign-in, roles and access | A1 to A7 in [self-service.md](detailed-todo/self-service.md#a-people-and-access) |

---

## Review what was built in this run

**This part is about finished work, not proposals.** The cards have the same form, but here the decision means: *yes*, it
stays; *no*, Claude takes it out again, with a new pull request if it is on `main` already. *Status* names the pull request
where you find it.

| # | What | Status | Your decision |
|---|---|---|---|
| [O31](#o31-the-tests-of-the-images-run) | The tests of the images run in CI | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| [O32](#o32-dependabot-can-update-again) | Dependabot can update again | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63); proof on its next weekly run | |
| [O33](#o33-the-scripts-folder-is-checked) | The scripts folder is checked | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| [O34](#o34-documents-match-the-code) | Documents match the code | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| [O35](#o35-terraform-refuses-a-misspelled-setting) | Terraform refuses a misspelled setting | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| [O41](#o41-our-own-checksum-for-each-chart) | Our own checksum for each chart | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| [Portal 2](#portal-2-the-real-rows-of-a-table) | The real rows of a table | ready, [#64](https://github.com/JoaoHFerreira/data_stack/pull/64); not tried on a cluster | |
| [Portal 3](#portal-3-what-the-checks-found) | What the checks found | ready, [#64](https://github.com/JoaoHFerreira/data_stack/pull/64); not tried on a cluster | |
| [Portal 6](#portal-6-what-is-broken-now) | What is broken now | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63); not tried on a cluster | |
| [Portal 7](#portal-7-follow-one-column-to-its-source) | Follow one column to its source | ready, [#63](https://github.com/JoaoHFerreira/data_stack/pull/63) | |
| [Portal 9](#portal-9-the-real-tables-to-bring-in) | The real tables to bring in | ready, [#66](https://github.com/JoaoHFerreira/data_stack/pull/66) | |
| O36 | Pull requests wait less for each other | in review, [#65](https://github.com/JoaoHFerreira/data_stack/pull/65) | |
| O43 | Images are tested before they are published | in review, [#67](https://github.com/JoaoHFerreira/data_stack/pull/67) | |
| O6 | A dashboard on gold in Metabase | being built | |
| O26 | Lineage of live and gold tables | being built | |
| O37 | A new source column is noticed | being built | |
| Portal 5 | Airflow, only reading | being built | |
| Portal 8 | SQL through Trino | being built | |
| Portal 4 | Links to dashboards | after O6 | |

### O31: The tests of the images run

*Trust*

**Before.** Four processors have tests that run their finished image. CI skipped them and was green.

**Now.** CI runs them right after it builds the image. A missing image is a failure, not a skip.

**Try it yourself.** Ask for the test of an image that does not exist:

```bash
make -C processors/duckdb/silver test-image IMAGE_TAG=not-there
```

You see `Failed: image duckdb-silver:not-there not found`.

**How to judge.**
- Is a red check better than a green one that tested nothing?
- In the pull request, does the `image` job of `spark-silver` show the step `make test-image` with passed tests?

**Checked.** The tests ran in CI for all seven images and passed
([run](https://github.com/JoaoHFerreira/data_stack/actions/runs/51093611628)). A missing image fails for all processors.

**Not checked.** The tests of `duckdb/bronze` and of the two Rust images only prove that the image starts, not that it moves data (O43).

**Decide.** *Yes*: keep it. *No*: broken images can pass again.

### O32: Dependabot can update again

*Trust*

**Before.** Its runs for the Helm charts and for DuckDB failed each week.

**Now.** The cause was another one than we had written down. Dependabot may not contact `docker.io`, nor the sites of the Airflow and
Kafka charts, and for those two it said nothing at all. The two sites are allowed now, and it no longer asks for the images: they are
[checked by hand](../k8s/README.md#upgrades). In bronze, one line decides the version of DuckDB and its extensions.

**Try it yourself.** After a Monday: on GitHub, *Insights*, *Dependency graph*, *Dependabot*. The lines for `/k8s/charts/*` and
`/processors/duckdb/bronze` have no warning.

**How to judge.**
- Is looking at the chart images by hand, from time to time, acceptable?

**Checked.** The causes, in the logs of the failed runs and on PyPI. The tests of `ci` and of DuckDB bronze pass.

**Not checked.** Dependabot itself: only its next weekly run can prove this.

**Decide.** *Yes*: keep it, and look after the next Monday. *No*: updates of these parts stay lost.

### O33: The scripts folder is checked

*Work with an LLM*

**Before.** `scripts/checkpoint.sh` saves a snapshot of unfinished work. In a linked worktree, where parallel assistants
work, it stopped with `index file smaller than expected`, and nothing was saved. CI never looked at the
two scripts.

**Now.** The snapshot works in a linked worktree too. CI checks both scripts for mistakes, and a test
saves from a linked worktree.

**Try it yourself.** This makes a second working folder, saves from it, and removes the folder.

```bash
git worktree add ../try-o33
cd ../try-o33 && echo new > example.txt
scripts/checkpoint.sh save "try"
scripts/checkpoint.sh show
cd - && git worktree remove --force ../try-o33 && git branch -D try-o33
```

You see `saved refs/checkpoints/...`, and `example.txt` in the list. One small local snapshot stays; it does no harm.

**How to judge.**
- Did it say `saved`, and is `example.txt` in the list?

**Checked.** The tests of `ci` pass; the new one fails with the old script.

**Not checked.** Nothing.

**Decide.** *Yes*: keep it. *No*: snapshots fail for parallel work.

### O34: Documents match the code

*Work with an LLM*

**Before.** Four documents said something that the code does not do, and one image had the tag `latest`, which changes by itself.

**Now.** The documents are right, and the image has a version. One correction is also a choice: the person who deploys to
production may approve the deployment, because with one maintainer nobody else could.

**Try it yourself.** `grep -n "alpine" airflow/docker-compose.yml` shows a version. For the choice, read the row `aws-prod` in
[ci/README.md](../ci/README.md#github-settings-to-configure).

**How to judge.**
- Do you agree that you may approve your own deployment until there is a second maintainer?

**Checked.** Each correction against the code. The version of the image exists.

**Not checked.** The setting on GitHub itself; there is no AWS deployment yet.

**Decide.** *Yes*: keep it. *No*: say which sentence is wrong.

### O35: Terraform refuses a misspelled setting

*Trust*

**Before.** `deletion_protecton = true` was accepted and ignored, so the databases would not have been protected.

**Now.** The plan stops: `Unknown key in stack: deletion_protecton. Known keys: ...`.

**Try it yourself.** It needs no AWS account:

```bash
make -C terraform test-unit
```

You see the run `misspelled_stack_key_is_refused` pass for dev and for prod.

**How to judge.**
- Should a typo stop a deployment?

**Checked.** The wrong key is refused, every real one is accepted, and a test fails when the list and the code differ.

**Not checked.** Nothing ran against AWS.

**Decide.** *Yes*: keep it. *No*: a typo is silent again.

### O41: Our own checksum for each chart

*Trust*

**Before.** Found during this work. We keep a checksum of each foreign Helm chart, so that a changed file is refused. Dependabot had raised
the monitoring chart without it, and the chart was then installed without our check.

**Now.** The checksum is there, and a test fails when a chart is raised without one.

**Try it yourself.** The first line pretends that the chart is still the old one; the last one takes it back.

```bash
sed -i 's/^kube-prometheus-stack   96.9.3/kube-prometheus-stack   96.9.1/' k8s/scripts/deps.lock
make -C ci test-unit
git checkout k8s/scripts/deps.lock
```

You see `test_every_chart_dependency_has_its_checksum` fail.

**How to judge.**
- Is one more line per chart update worth it?

**Checked.** The tests of `ci`, and lint and tests of the charts with the new version.

**Not checked.** The chart in a cluster: CI does that.

**Decide.** *Yes*: keep it. *No*: remove the test, and updates need no extra line.

### Portal 2: The real rows of a table

*Find and trust*

**Before.** The portal said "not connected yet" for rows, size and freshness. The lake had one key, and it could change everything.

**Now.** A table shows its real columns, number of rows, size, when it was loaded, and a few rows without the personal columns. The
portal has a key of its own that can only read, and that cannot open the rejected rows.

**Try it yourself.** This needs the [demo](demo.md) on a strong computer:

```bash
make demo
export KUBECONFIG=$PWD/.demo/kubeconfig
k8s/.bin/kubectl -n lake port-forward svc/minio 9000 &
export PORTAL_LAKE_URI=s3://lake PORTAL_LAKE_ENDPOINT=http://localhost:9000
export PORTAL_LAKE_ACCESS_KEY=lake-reader PORTAL_LAKE_SECRET_KEY=minioadmin-dev-only
make -C portal serve
```

Open <http://localhost:8100/#table-silver-commerce-orders>. You see "Loaded ... ago", the number of rows, the size, a few rows, and
"6 columns not shown". Then stop the portal with Ctrl-C, run `kill %1`, start the portal and open the page again: "The lake does not
answer", and the rest of the page still works.

**How to judge.**
- Do you see enough to know that this is the table you need?
- Is it right that no row is shown of a table whose personal columns nobody has marked? Today that is so for all live and raw tables.

**Checked.** The tests with a real MinIO, and files written by the real silver job: the key of the portal cannot write. The page was also
opened with the real pipeline's tables in a folder.

**Not checked.** The commands above on a cluster: none starts on this machine. AWS, and large tables.

**Decide.** *Yes*: keep it. *No*: say what should not be shown.

### Portal 3: What the checks found

*Trust*

**Before.** The portal listed the rules of a table, but not whether the data follows them.

**Now.** Each rule has its result of the last run, with the number of bad rows. Fourteen small boxes show the last days. A day without a
run is grey: it is not the same as a day that passed.

**Try it yourself.** Use the commands of [Portal 2](#portal-2-the-real-rows-of-a-table), and look at *Checks* on the same page. You see "All
rows pass" under each rule, "Last run with results", and grey boxes for the days before the demo. For a bad row: `make demo-break-row`,
then `make demo-run`, and load the page again.

**How to judge.**
- Would you use a number from this table today? Does the page help you to decide?
- Do you see the difference between "no result" and "passed"?

**Checked.** The tests with results that the real silver job wrote: one bad row for each rule, and a day without a run.

**Not checked.** The commands on a cluster. Gold tables have no stored results, and their page says so. Live tables have no checks, and
their page does not say it yet ([T4](#t4-say-when-nothing-checks-a-table)).

**Decide.** *Yes*: keep it. *No*: say what confuses you.

### Portal 6: What is broken now

*Trust*

**Before.** The alerts of the platform were visible only in Prometheus, in technical words.

**Now.** *Home* says what each alarm means for the data, since when, and what to do. Each live table shows how far it is behind. What
Prometheus cannot see is called unknown: silence is not good news.

**Try it yourself.** Without a cluster, with an empty Prometheus:

```bash
docker run -d --name portal-demo-prom -p 127.0.0.1:9090:9090 prom/prometheus:v3.17.0
PORTAL_PROMETHEUS_URL=http://localhost:9090 make -C portal serve
```

*Home* says "No alarm fires, but not everything can be seen". Then run `docker stop portal-demo-prom` in a second terminal and load
the page again: this part says that Prometheus does not answer, and the rest still works. `docker rm -f portal-demo-prom` cleans up.

**How to judge.**
- Would you know what to do when an alarm shows, without asking an engineer?

**Checked.** With a real Prometheus, our real alert rules and invented numbers: a failed pipeline and a late table show up. Attempts
to change Prometheus are refused.

**Not checked.** The portal next to the installed chart: no cluster starts on this machine.

**Decide.** *Yes*: keep it. *No*: alarms stay for engineers.

### Portal 7: Follow one column to its source

*Trust*

**Before.** The portal showed which table feeds which, but not where one column comes from.

**Now.** Choose a column of a clean table and read its way back in plain words, up to the company system. When the files do not
prove an answer, the page says "We cannot tell, because ..." and does not guess.

**Try it yourself.**

```bash
make -C portal serve
```

Open <http://localhost:8100/#lineage-silver-commerce-orders> and choose the column *Grand total*. You see: clean, changed to
`decimal(12,2)`; raw copy, unchanged; starts in PostgreSQL, database `commerce`. Then choose *Status*: we cannot tell.

**How to judge.**
- Do you understand the way back without help?
- Is "We cannot tell" better for you than an answer that is probably right?

**Checked.** The tests of the portal, with the real pipelines. The page on a computer and on a phone.

**Not checked.** Many columns say "we cannot tell", because the pipelines do not name them. The lake knows them: that is a next step.

**Decide.** *Yes*: keep it. *No*: say what confuses you.

### Portal 9: The real tables to bring in

*Build*

**Before.** "Bring data in" offered invented tables only.

**Now.** It offers the real tables of both source databases, and marks the columns that sound personal. The portal sees names and
types. It cannot read a row. Sending is not real yet: nobody receives the request, and the page says so.

**Try it yourself.** It needs Docker. **Did you use the simulator before?** Its old databases do not know the new user. Then run
`docker compose down -v` in `oltp_simulator` first, which **deletes all data of the simulator**. The first line below also replaces your
file `.env`.

```bash
cd oltp_simulator && cp .env.example .env
docker compose --profile seed run --rm seed
export PORTAL_SOURCES=postgres://catalog_reader@localhost:15432/commerce,mysql://catalog_reader@127.0.0.1:13306/operations
PORTAL_SOURCES_PASSWORD=change-me-catalog make -C ../portal serve
```

Open <http://localhost:8100/#create-pipeline>. Six tables are offered, such as *Suppliers* and *Purchase orders*; 12 are *Already in the
platform*. Choose *Suppliers* and press *Next* twice: the page waits until you decide about Tax id, Contact name, Contact email and
Phone. The portal cannot read a row. To see that, in a second terminal, in `oltp_simulator`:

```bash
docker compose exec -e PGPASSWORD=change-me-catalog postgres \
  psql -h 127.0.0.1 -U catalog_reader commerce -c 'SELECT * FROM crm.customers'
```

You see `permission denied`.

**How to judge.**
- Do you recognise the tables by their names?
- Is it good that a person must decide about each column that sounds personal?

**Checked.** The tests with real PostgreSQL and MySQL. For this card: the page with both databases, the refused `SELECT`, and one database
stopped: the other one stays.

**Not checked.** A cluster, AWS, and a database that asks for an encrypted connection. MySQL can show some values of a column to this user, if
somebody made statistics of it ([how to avoid it](../portal/README.md#source-databases)).

**Decide.** *Yes*: keep it. *No*: the form offers samples until step 12.

### Add a card

Copy this, fill in each part, and put a link to it in the table. Keep it on one screen. Write only commands that
you ran, and what they really showed.

```markdown
### ID: What is true now, in a few words

*Find, trust, ask, build, use, or work with an LLM*

**Before.** The problem, in two or three sentences.

**Now.** What changed, with one small example.

**Try it yourself.** Commands or clicks, and what you see.

**How to judge.** Two or three questions with yes or no.

**Checked.** Commands and their real results.

**Not checked.** What was not run, and why.

**Decide.** What yes and no mean here.
```

## How this page is kept

- A **yes** becomes a row with an `O` number in [CHECKLIST.md](CHECKLIST.md#open-points), which holds the status.
- The pull request that finishes a task removes its card and its row here.
- A **no** removes the card too. The reason goes into the
  [decisions](CHECKLIST.md#decisions), so that nobody proposes it again.
- A review card leaves this page when the owner has decided, also if its pull request is merged already.
