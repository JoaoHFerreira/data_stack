# Data portal

The front door of the platform: a page where people find a table, bring data in, build a gold table,
follow lineage and give data to an app, without knowing this repository or Kubernetes.

**Status: only the user interface.** It works with sample data in the browser. It is not connected to
the lake, Airflow or Git, and nobody receives the requests. It follows
[self-service.md](../docs/detailed-todo/self-service.md), which lists what a self-service platform
needs; [the table below](#from-the-analysis-to-the-screens) says where each point is.

## Run it

Needs Node 22.

```bash
make -C portal run    # http://localhost:5173, reloads while you edit
make -C portal build  # one file, portal/dist/index.html: open it in a browser
```

## The screens

| Screen | What a person does there |
|---|---|
| Home | search in their own words, choose a task, see what is late or broken |
| Data | find a table by name, meaning, column or subject |
| One table | meaning, owner, freshness, checks, a look at the rows, **Explain**: the rows behind one number |
| Create: bring data in | choose a table or a CSV file, decide about personal data, choose rules, time and owner |
| Create: combine tables | choose numbers, splits and filters; the result, a chart and the SQL change while they choose |
| Create: give data to an app | choose fields and filters, try the answer, copy the call |
| Create: ask for missing data | say what is needed; the page shows what we may have already |
| Lineage | follow a table or one column from the system to the app |
| Requests | each request, its automatic checks, and how far it is |
| Help | short guides, and the words that everybody uses in the same way |

"I am a" at the top changes the order and the detail: a business user starts with gold tables, an
analyst also sees clean tables and SQL, a data scientist also raw tables and Python.

## Rules in the design

- **A number is never counted twice.** When tables are combined, only ways that give at most one row
  are offered: an order leads to one customer, but not the other way round.
- **Personal data needs a decision.** A pipeline does not go on before each personal column is masked,
  left out or kept with access control. Gold tables and APIs do not offer personal columns.
- **Nothing is live before the owner agrees.** Each form ends in a request.
- **A warning travels.** A gold table says when a table before it is late or has bad rows.

## From the analysis to the screens

"Screen" means that a person can see and use it here with sample data. Nothing behind it is built by
this folder.

| Part of [self-service.md](../docs/detailed-todo/self-service.md) | Has a screen | Has no screen yet |
|---|---|---|
| A. People and access | A2 the three kinds of user (it changes the view, not the rights), A5 ask for access that ends by itself | A1 sign-in, A3 and A4 rights per domain, column and row, A6 audit, A7 HTTPS |
| B. Find it and trust it | B1 catalog, B2 meaning, owner and columns per table, B3 lineage by column and rows behind a number, B4 checks of the last 14 days, B5 marks, B6 business terms | – |
| C. Bring data in | C1 template, C2 shared rules, C3 and C4 only as a request for a new source, C7 a file (CSV) | C5 read only what changed, C6 a source column that changes |
| D. Build something with it | D1 gold tables, D2 a new gold table without an engineer | D3 own copy to try, D4 load past days again, D5 notebooks |
| E. Use it | E1 the SQL to copy, E4 data API | E2 Metabase, E3 shared metrics, E5 exports, E6 questions in plain language |
| F. Keep a mistake small | F4 checks on each request, F5 the owner decides (played by the visitor), F6 personal data marked and masked | F1 limits, F2 cost, F3 limit per query, F7 delete one person, F8 how long data is kept |
| G. Keep it running | G3 who takes care of a problem, G4 the time a table is promised for, G7 what is late or broken | G1, G2, G5, G6, G8 are not screens of this portal |
| H. Help people use it | H1 guides, H3 a front page | H2 demo, H4 a place to ask, H5 measure use |
| I. Only if we sell it | – | all: the owner has not decided to sell it |

## What comes next

1. A small backend that reads the real catalog: table contracts, lineage and quality results.
2. "Send for approval" opens a pull request with the pipeline YAML, so that Git stays the only way in.
3. Sign-in and rights, before anybody outside the data team uses it.

## Deployment requirements

None yet: no image, no secrets, no ports. The build is one static file.
