# The portal's own tables

**Status: a design, not built.** The sign-in itself [is built](../../portal/README.md#signing-in), and stores nothing. This page is part of step 13, *Sign-in and roles*, of the [portal's list](portal-connections.md#last-needs-a-design-or-does-not-exist-yet).
The SQL below was run once on PostgreSQL 16, with the cases that it must refuse. The [owner decides](#what-the-owner-decides) first.

**In short.** Today the [portal](../../portal/README.md) has no database, and needs none: one person uses it, on one computer. When other
people sign in, it must remember who they are, what they may do and who asked for what. Nothing else in the platform knows that.

## What goes in, and what does not

One rule: **the portal stores only what nobody else knows.** A copy of something becomes wrong the day the original changes.

| What | Where it lives | In the portal's tables |
|---|---|---|
| Tables, their meaning, owner and rules; pipelines; business rules | Git | no |
| The files of a request, and whether somebody merged them | Git, later GitHub | no, only how to find them |
| Runs, alerts, rows, results of checks, dashboards | Airflow, Prometheus, the lake, Metabase | no |
| Passwords, tokens and keys, also the one for GitHub | the environment of the server | **never** |
| Who a person is | the sign-in of the company | the id that it gives, and a name to show |
| What a person may do | nobody | yes |
| Who asked for what, and with which choices | nobody: a branch is written by "Data portal" | yes |
| Who may see a table, until when, and who agreed | nobody | yes |
| A form that is half filled in | the browser, so it is lost on another computer | yes |
| Who looked at which rows | nobody | yes |

## The tables

```mermaid
erDiagram
  person ||--o{ role_grant : has
  person ||--o{ request : sends
  person ||--o{ table_access : asks
  person ||--o{ draft : keeps
  person ||--o{ activity : leaves
```

| Table | One row is | Needed for |
|---|---|---|
| `person` | somebody who signed in once | all others (A1) |
| `role_grant` | one role of one person, in one domain or in all | who may ask and approve (A2, F5) |
| `request` | one request that was sent | "asked by" on Requests, and its number in the pull request (F4) |
| `table_access` | one question to see a table, with the answer | access that ends by itself (A5) |
| `draft` | one form that a person has not sent | going on later, on another computer |
| `activity` | one thing that somebody did | who read what (A6), which tables nobody uses (H5) |

Codes such as A2 are items of [self-service.md](self-service.md#everything-that-is-missing).

```sql
CREATE SCHEMA portal;

CREATE TABLE portal.person (
  person_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  subject     text NOT NULL UNIQUE,          -- the id that the sign-in gives; a name can change
  name        text NOT NULL,                 -- read again at each sign-in
  first_seen  timestamptz NOT NULL DEFAULT now(),
  left_at     timestamptz                    -- set: may not come in. The row stays for the history
);

CREATE TABLE portal.role_grant (
  person_id   bigint NOT NULL REFERENCES portal.person,
  role        text NOT NULL CHECK (role IN ('reader', 'builder', 'approver', 'admin')),
  domain      text NOT NULL DEFAULT '*',     -- a folder of analytics/tables; '*' is every domain
  granted_by  bigint REFERENCES portal.person,  -- empty: the first admin, from the settings
  granted_at  timestamptz NOT NULL DEFAULT now(),
  taken_by    bigint REFERENCES portal.person,
  taken_at    timestamptz,                   -- set: does not count any more. The row stays for the history
  grant_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  CHECK (num_nulls(taken_by, taken_at) IN (0, 2))
);
CREATE UNIQUE INDEX one_open_grant ON portal.role_grant (person_id, role, domain) WHERE taken_at IS NULL;

CREATE TABLE portal.request (
  request_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  proposal_id text NOT NULL,                 -- the id at the code host. Not unique: a refused one can be sent again
  person_id   bigint NOT NULL REFERENCES portal.person,
  title       text NOT NULL,
  asked       jsonb NOT NULL CHECK (asked ? 'version' AND asked ? 'kind'),  -- as in requests.py
  sent_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON portal.request (proposal_id, sent_at DESC);

CREATE TABLE portal.table_access (
  access_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id   bigint NOT NULL REFERENCES portal.person,
  table_path  text NOT NULL,                 -- silver/commerce/orders
  reason      text NOT NULL CHECK (reason <> ''),
  ends_on     date NOT NULL,                 -- no access is for ever
  asked_at    timestamptz NOT NULL DEFAULT now(),
  allowed     boolean,                       -- empty: nobody has answered yet
  decided_by  bigint REFERENCES portal.person,
  decided_at  timestamptz,
  CHECK (num_nulls(allowed, decided_by, decided_at) IN (0, 3)),
  CHECK (decided_by <> person_id),           -- nobody says yes to themselves
  CHECK (ends_on >= (asked_at AT TIME ZONE 'UTC')::date)
);
CREATE UNIQUE INDEX one_open_question ON portal.table_access (person_id, table_path) WHERE allowed IS NULL;

CREATE TABLE portal.draft (
  person_id   bigint NOT NULL REFERENCES portal.person ON DELETE CASCADE,
  form        text NOT NULL,                 -- bring-in, build-gold ...
  content     jsonb NOT NULL,
  saved_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (person_id, form)
);

CREATE TABLE portal.activity (
  activity_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id   bigint NOT NULL REFERENCES portal.person,
  action      text NOT NULL CHECK (action IN ('signed in', 'looked at rows', 'asked numbers', 'sent a request', 'decided')),
  table_path  text,
  at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON portal.activity (at);
CREATE INDEX ON portal.activity (table_path, at);

-- The server connects as portal_app, which owns nothing.
CREATE ROLE portal_app LOGIN;
GRANT USAGE ON SCHEMA portal TO portal_app;
GRANT SELECT, INSERT, UPDATE ON portal.person, portal.table_access TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON portal.draft TO portal_app;
GRANT SELECT, INSERT, UPDATE (taken_by, taken_at) ON portal.role_grant TO portal_app;  -- taken away, never deleted
GRANT SELECT, INSERT ON portal.request, portal.activity TO portal_app;  -- history: added to, never changed
```

## Why like this

- **The state of a request is not stored.** The code host knows it. A copy would say "waiting" about a request that was merged.
- **`asked` is kept whole, as the page sent it.** It has a `version`, and [requests.py](../../portal/server/src/portal_server/requests.py)
  checks it. Columns for each form would need a change of the database for each new question.
- **`activity` has no rows, values or SQL of anybody**, only that a table was looked at. Otherwise personal data would leave the lake
  by the back door.
- **A table is named by its path**, as in Git and in the lake. Nothing can check that it exists, so the server does.
- **PostgreSQL**, because Airflow and Metabase already keep their own data in it here. The portal gets a database of its own, never one in
  `commerce`: that one plays the company.

## What is kept about a person

Two versions. **The smaller one is enough for everything that is planned:**

| | Id and name | Id, name and e-mail address |
|---|---|---|
| Show who asked, answered or gave a role | yes | yes |
| Two people with the same name | their id tells them apart: each sees their own on the page, and an admin sees it next to the name | the address does |
| Give a role to somebody who never signed in | no: they sign in once, see that they have no role, and ask | yes, but an address that is typed wrong, or that a new colleague gets later, gives the role to the wrong person |
| Send a message | no, and the portal sends none | possible |
| When it leaks | who works with data | the same, and where to reach them |

**Recommended: id and name.** An address can be added later with one column, and people fill it by signing in again. The other way
round, copies stay in the backups. An id is personal data as well, also without the name, so none is stored before the owner says yes.

What else to know about it:

- The name comes from the provider at each sign-in, and nobody types it here. A provider that gives no name: the page shows the id.
- **A person who leaves** gets `left_at`. After a time that the owner chooses, the name becomes "Somebody who left" and the id a random
  text. Their requests and answers stay, without saying whose they were. If they come back, they are a new person.

## Roles

| Role | May, in its domain |
|---|---|
| `reader` | see the tables, ask numbers, see rows without personal columns |
| `builder` | the same, and preview, try and send a request |
| `approver` | the same as a reader, and answer who may see a closed table (13c) |
| `admin` | give and take roles, and say that somebody left. **Not** read data: that takes a role of its own |

Somebody without a role sees their name, their id and "You have no role yet", and nothing else.

**An admin can give themselves a role.** With one maintainer nobody can forbid that, so it stays visible: everybody who has a role sees the
list of all roles, with who gave and took each one and when, also those that ended. A role is never deleted, only ended.

**The first admin.** Nobody can give the first role, so a setting does: `PORTAL_FIRST_ADMIN` with the id of one person, who reads it on
the page after signing in. The rules:

- It works only while nobody is admin, so it is no back door when it is forgotten there. Somebody with `left_at` does not count as admin.
- It never works for a person who has left.
- The last admin cannot take that role from themselves, and cannot set their own `left_at`.
- **The way back**, when the last admin is gone and nobody could say so in the portal: whoever holds the password of the owner of the
  tables sets `left_at` on that person with one line of SQL. Then the setting works again. The build writes it down as a runbook.

**Losing access:**

| What happens | From when | An open session |
|---|---|---|
| an admin takes a role away | the next request | stays, and can do less |
| an admin sets `left_at`, which also ends all roles of that person | the next request | ends |
| the company closes the account at the provider | the next sign-in, so **after at most eight hours** | goes on until then. The portal keeps no token, so it cannot ask. To be faster, an admin sets `left_at` |

This works because the role is read from the database **at each request** and is never kept in the session.

## Every address and its role

One table in the code says who may use an address. **An address that is not in it is closed**, for everybody.

| Address | Needs |
|---|---|
| `GET /`, `GET /api/health` | nothing: the page has no real data in it |
| `GET /api/sign_in/start`, `/return`, `/me`, `POST /api/sign_in/end` | nothing: they are about the one who asks |
| `GET /api/catalog` | `reader` in one domain or more. The answer has only [their part](#what-the-catalog-shows) |
| `GET /api/lake/rows/<table>` | `reader` in the domain of the table |
| `POST /api/query_engine/ask`, `/explain`, `GET /api/query_engine/values/<table>/<column>` | `reader` in the domain of the table |
| `POST /api/query_engine/try`, `POST /api/code_host/preview`, `/propose` | `builder` in the domain of the new table, and `reader` in that of each table that it uses |
| new: the list of roles, to see | any role |
| new: give and take a role, say that somebody left, and see people without a role | `admin` |

`builder` and `approver` count as `reader` in the same domain.

How it is checked:

1. **One place before every address** looks it up in the table. It refuses somebody who is not signed in (401), who has no such role in
   any domain (403), and an address that is not listed (403).
2. **The address itself checks the domain**, because the table it is about can be in the question.
3. **A test compares the list with all addresses of the server, both ways**, with every tool connected: some addresses exist only then. A
   new address without a line fails it, and so does a line without an address, and anything that the place of point 1 does not see.
4. **A second test asks every address** as nobody, as somebody without a role, and with each role, in the right domain and in another one.

### What the catalog shows

The catalog is more than tables: every tool adds to it. Somebody who may read one domain gets:

| Part | They get |
|---|---|
| tables, and the domains to choose from | those of their domains, and the source tables that these are made from |
| inside a table: made from, used by, the columns that decide its rows, dashboards | a name of another domain is left out, and the page says "and others that you may not see", without a number |
| source databases, and their tables that nobody brought in | nothing. Only a `builder` gets them, because the names can already say much |
| pipelines | those that make a table that they see |
| alerts | those that name only tables that they see. The rest, and what cannot be told, only with a role in all domains |
| requests | those that change only files of their domains. In step 13b also their own |
| files that could not be read | those of their domains |
| terms, owners, connected tools, version | all: they name no table |

**A part that is not in this list is left out**, also a new key inside a table: the server builds the answer from what is listed, and does
not remove things from the whole. Today there is only the domain `commerce`, so the test invents a second one that uses the same tables,
and looks for its names in the whole answer.

The cookie of the session is now sent to `/api/sign_in` only, so step 3 widens it to `/api`.

**A page that hides a button protects nothing.** The page reads the roles only to show what somebody can do.

## The database

- **When the roles count:**

  | Sign-in | Database | The server |
  |---|---|---|
  | no | no | as today: everything is open, only on this computer |
  | yes | no | as today: a name and no rights, only on this computer |
  | no | yes | **does not start**: roles for nobody are a mistake in the settings |
  | yes | yes | the roles count. After step 2 only for the admin's addresses, so the page says "Roles are not checked everywhere yet" and the server stays on this computer. After step 3 everywhere, and it may listen for others |
- **The password** comes from the environment (`PORTAL_DATABASE_PASSWORD`), next to the address without a password. The portal is not
  deployed yet. When it is, both come from a Kubernetes Secret that the [runtime contract](../../k8s/RUNTIME_CONTRACT.md) names. Two users:
  one that owns the tables and changes them, and `portal_app` for the server.
- **When it is away,** every address that needs a role answers 503 with a sentence: closed, never open. Signing in fails too. The page, its
  health and all pipelines go on.
- **The backup** is one file of the whole schema, made by `pg_dump`. It has names in it, so it needs the same care as the database. Each
  is deleted after 30 days, so a name can live that much longer in a backup. Somebody whose name was taken out must not come back
  with an old backup: after restoring one, the same Job takes the names out again.
- **Reading it back** is a test, not a promise: it makes people and roles, backs up, restores into an empty database, and compares all
  rows. Then the server starts on the copy, and the same person has the same role. When the portal is deployed, a job does this with the
  newest file each week and reports it.

## Rules for the build

1. **The database being away stops the portal, and nothing else.** No pipeline ever depends on it.
2. The server refuses to listen for others before it has a sign-in, and a [check of the role](#every-address-and-its-role) on **every** address.
3. Changes of the tables are numbered SQL files in Git, run once each by a Job before the new server starts.
4. The admin's own addresses check the role from their first day, in step 2: they do not wait for step 3.
5. A [backup](#the-database) that is read back: this is the first data of the platform that cannot be made again from the sources and Git.
6. **A restored backup also brings back access** that was taken away after it was made. So after restoring, the portal stays closed until
   an admin has compared the roles and the keys of applications, and the page shows the time of the backup.
7. An ended role stays ended: a rule in the database refuses every change of such a row, with a test.

## In which order

| Part | What | People see |
|---|---|---|
| 13a | the sign-in ✅, `person`, `role_grant` | their name in place of "I am a"; only builders can send |
| 13b | `request`, `activity` | who asked, on Requests. The pull request has only the number of the request |
| 13c | `table_access` | ask for a table, get a yes or a no, and an end date |
| 13d | `draft` | a form goes on where they left it |

Not before the sign-in: without it every row would belong to the same unknown person.

## What the owner decides

| Question | Recommended |
|---|---|
| May the portal keep who signed in? | yes, the [id and the name](#what-is-kept-about-a-person), without the e-mail address |
| When somebody leaves: how long is their name kept? | 90 days, then only "Somebody who left". In the backups at most 30 days longer |
| May the name of who asked be in the pull request? | no: this repository is public. The name only in the portal, and a number in the pull request |
| What does somebody see who signs in and has no role? | nothing, until an admin gives one |
| May everybody with a role see who has which role? | yes: only so an admin who gives themselves a role is seen. The smaller choice: only admins and approvers |
| Which sign-in ([question 8](../QUESTIONS.md#needs-some-thought))? | the one that the company already has |
| Who gives a role: an admin in the portal, or the groups of that sign-in? | the portal first: it works with any sign-in. Groups when there are more than about 20 people |
| How long is `activity` kept? | 90 days, then only counts per table, without names. Ask whoever answers for privacy. A Job deletes the old rows: the server may not |
