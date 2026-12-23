# The portal's own tables

**Status: a design, not built.** It is part of step 13, *Sign-in and roles*, of the [portal's list](portal-connections.md#last-needs-a-design-or-does-not-exist-yet).
The SQL below was run once on PostgreSQL 16, with the cases that it must refuse. The [owner decides](#what-the-owner-decides) three things first.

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
| Who a person is | the sign-in of the company | a name and an address, to show them |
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
| `request` | one request that was sent | "asked by" on Requests and in the pull request (F4) |
| `table_access` | one question to see a table, with the answer | access that ends by itself (A5) |
| `draft` | one form that a person has not sent | going on later, on another computer |
| `activity` | one thing that somebody did | who read what (A6), which tables nobody uses (H5) |

Codes such as A2 are items of [self-service.md](self-service.md#everything-that-is-missing).

```sql
CREATE SCHEMA portal;

CREATE TABLE portal.person (
  person_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  subject     text NOT NULL UNIQUE,          -- the id that the sign-in gives; an address can change
  name        text NOT NULL,
  email       text NOT NULL,
  first_seen  timestamptz NOT NULL DEFAULT now(),
  left_at     timestamptz                    -- set: may not sign in. The row stays for the history
);

CREATE TABLE portal.role_grant (
  person_id   bigint NOT NULL REFERENCES portal.person,
  role        text NOT NULL CHECK (role IN ('reader', 'builder', 'approver', 'admin')),
  domain      text NOT NULL DEFAULT '*',     -- a folder of analytics/tables; '*' is every domain
  granted_by  bigint REFERENCES portal.person,  -- empty: the first admin, from the settings
  granted_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (person_id, role, domain)
);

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

-- The server signs in as portal_app, which owns nothing.
CREATE ROLE portal_app LOGIN;
GRANT USAGE ON SCHEMA portal TO portal_app;
GRANT SELECT, INSERT, UPDATE ON portal.person, portal.table_access TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON portal.role_grant, portal.draft TO portal_app;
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

## Rules for the build

1. **The database being away stops people from signing in and asking, and nothing else.** No pipeline ever depends on it.
2. The server refuses to listen for others before it has a sign-in, and a check of the role on **every** route, not only a hidden button.
3. Changes of the tables are numbered SQL files in Git, run once each by a Job before the new server starts.
4. The password comes from a Kubernetes Secret, listed in the [runtime contract](../../k8s/RUNTIME_CONTRACT.md).
5. A backup: this is the first data of the platform that cannot be made again from the sources and Git.

## In which order

| Part | What | People see |
|---|---|---|
| 13a | the sign-in, `person`, `role_grant` | their name in place of "I am a"; only builders can send |
| 13b | `request`, `activity` | who asked, on Requests and in the pull request |
| 13c | `table_access` | ask for a table, get a yes or a no, and an end date |
| 13d | `draft` | a form goes on where they left it |

Not before the sign-in: without it every row would belong to the same unknown person.

## What the owner decides

| Question | Recommended |
|---|---|
| Which sign-in ([question 8](../QUESTIONS.md#needs-some-thought))? | the one that the company already has |
| Who gives a role: an admin in the portal, or the groups of that sign-in? | the portal first: it works with any sign-in. Groups when there are more than about 20 people |
| How long is `activity` kept? | 90 days, then only counts per table, without names. Ask whoever answers for privacy. A Job deletes the old rows: the server may not |
