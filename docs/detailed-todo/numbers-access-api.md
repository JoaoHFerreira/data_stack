# One meaning per number, access by role, and data for applications

**Status: decided on 29 December 2026; the semantic layer, step 1 of the sign-in and the first API are built.** The owner asked to attach three
concepts to the plan: a semantic layer, access by role in the portal (RBAC), and APIs as products. All three were in the plan
already, under other names and without steps. This page gives each one a name, a place and steps.

| Concept | In plain words | Where it is in the plan |
|---|---|---|
| **Semantic layer** | each important number is defined once, and every tool uses that definition | [roadmap, chapter 4](../ROADMAP.md#chapter-4-usable-data), "Shared metric definitions"; [E3](self-service.md#e-use-it) |
| **Access by role** | the portal knows who you are, and your role decides what you see and may do | [roadmap, chapter 5](../ROADMAP.md#chapter-5-controlled-access); [A1, A2 and A5](self-service.md#a-people-and-access); [step 13](portal-connections.md#last-needs-a-design-or-does-not-exist-yet), with its [tables](portal-database.md) |
| **API as a product** | an application gets data from an address that has an owner, a description, a version and limits | [roadmap, chapter 5](../ROADMAP.md#chapter-5-controlled-access), "Data API"; [E4](self-service.md#e-use-it); [step 17](portal-connections.md#last-needs-a-design-or-does-not-exist-yet) |

All three stand on the **gold tables**: they are the data products that people, dashboards and applications use.

## The order

```mermaid
flowchart LR
  G[(gold tables)] --> N["semantic layer:<br/>what a number means"]
  N --> D[dashboards and portal]
  R["sign-in and roles:<br/>who may see it"] --> D
  N --> A["API as a product"]
  R --> A
```

1. **Semantic layer first.** It needs no other step, and shows its use at once.
2. **Sign-in and roles second.** It is needed before anybody else uses the portal, and it is the larger work.
3. **The API last.** Without 2 it cannot know who asks. Without 1 each application gets its own idea of a number.

1 and 2 do not need each other, so they can change places. Only 3 has to come last. Each step below is meant to be one
pull request that works by itself and can be taken back alone.

## 1. Semantic layer

**What a person can do afterwards.** Ask the portal for "share on time per carrier" and get the number of the dashboard,
with its meaning and its owner. Somebody who builds a dashboard takes a number by its name and writes no formula.

**Today.**

- The meanings are in [business-rules.md](../business-rules.md), for people. No program reads them.
- The [dashboard](../../analytics/dashboards/commerce/sales_and_deliveries.yaml) takes net sales, orders, average order value and
  the share on time by their names. Only "Ten best-selling products" has its own sum: it ranks products, and is no shared number.
- The portal's *Ask this table* answers with the same four, and otherwise only adds up. An average or a share without a
  definition is refused, because the average of averages is wrong.

**The idea.** One small file per number, next to the [table descriptions](../../analytics/README.md). It names the table, the
formula, the columns by which the number may be split, the rule it follows and its owner. The format, with the first
number, is in [analytics/](../../analytics/README.md#metrics-one-definition-for-each-number).

`business-rules.md` stays the place where the owner decides what a number means; the file is how a program reads it.

| Step | What | The proof, without an account |
|---|---|---|
| 1 ✅ | First a comparison on half a page: the share on time in a file of our own, in dbt's semantic layer and in Metabase's metrics. Then the format, a check of it, and this first number | CI refuses a file with an unknown table or column, or without an owner or rule |
| 2 ✅ | Dashboards take a number by its name; the two copies of the formula go | the published SQL gives the same results as before, on the Trino of the tests. [Lineage](../../lineage/README.md) of the dashboard still finds its columns |
| 3 ✅ | The portal shows the numbers of a table, with meaning and owner | the page of the table, from the real files |
| 4 ✅ | *Ask this table* can use them | the portal and the dashboard give the same share for the same carrier |
| 5 ✅ | The other numbers of the dashboard: net sales, orders, average order value | the same comparison. An amount without its currency is refused |

**Our own files, or a tool?** Step 1 built the share on time per carrier with both tools that the project already has. Both gave
the right answer, also an empty one for a carrier without deliveries.

| Way | What we saw | The price |
|---|---|---|
| dbt with MetricFlow (dbt 1.12, dbt-metricflow 0.16) | right, with readable SQL; dbt also writes the definition in an open format for other tools | a dbt model for each gold table, because a source is refused, and a table of days. It refuses the name `month`, which is a column of ours. Packages of about 365 MB for whoever asks a number |
| Metrics of Metabase (0.66) | right, and easy to use for whoever builds a question by clicking | the definition lives in Metabase's own database, not in Git. The portal and an API would depend on Metabase |
| **Our own files: chosen** | one file that the portal, lineage and the dashboards can read | we write the check and the use of it ourselves |

We have few numbers, each on one table. **Compare again when a number needs two tables, or when there are more than about
twenty.** dbt is then the first candidate: a file of ours has the same parts as a metric there.

**Waits for the owner:** nothing for these steps. A new number, or another meaning of one, is always the owner's.

## 2. Sign-in and roles

**What a person can do afterwards.** Sign in with the account of the company, see their name, and see only what their role
allows. Somebody without access asks for a table and gets a yes or a no, with an end date.

**Today.** A person can [sign in](../../portal/README.md#signing-in), and an admin can give them a [role](../../portal/README.md#people-and-roles).
Roles decide who sees which table. The portal still listens only to its own computer, until the owner opens it. The four roles are
*reader*, *builder* and *approver*, each for one domain or for all, and *admin*, always for all ([the tables](portal-database.md#the-tables)).

| Step | What | The proof, without an account |
|---|---|---|
| 1 ✅ | A sign-in connector for OpenID Connect, a standard that Google, Microsoft and most others speak | against a stand-in on kind. A wrong, old or foreign token is refused |
| 2 ✅ | The portal's first database, with people and roles (13a), its password and its [backup](../../portal/database/README.md), and [the page](../../portal/README.md#people-and-roles) where an admin gives and takes them | a role given to somebody is there after a restart; the backup is read back |
| 3 ✅ | The check of the role on **every** address of the server: [the list](portal-database.md#every-address-and-its-role) | a test goes through all addresses, with each role and with nobody signed in |
| 4 | Who asked for what, and who looked at what (13b) | an admin sees the name in *Requests*, and nobody else does. No row and no value is kept |
| 5 | Ask for a table, answer, and let it end (13c) | nobody says yes to themselves; only an admin sees who asked ([question 52](../QUESTIONS.md#needs-some-thought): the approver too?); on the day after the end the table is closed |

Saving a half-filled form (13d) comes later. **The server answers only on its own computer** until the owner allows
others. Before that, two [decisions](../CHECKLIST.md#decisions) must be built: everybody with a role sees the roles, and the name of
somebody who left goes after 90 days.

**The stand-in is not a choice of product** (the owner agreed on 29 December 2026). The advice stays to use the [sign-in that the company has](self-service.md#what-the-owner-decides)
and not to run our own. Keycloak, a free sign-in server, may play that company in the tests on kind, and nowhere else.

**What this does not do.** The roles are for the portal. Trino, Metabase and Airflow keep their own users, so a person with a
password there still sees what that user sees (A1, A3 and A4 in [self-service.md](self-service.md#a-people-and-access)).

**Waits for the owner:** [question 8](../QUESTIONS.md#needs-some-thought). The steps are built and tried before the company's
sign-in is known. Connecting the real sign-in stays with the owner: it needs an
account there and a secret.

## 3. API as a product

**What a person can do afterwards.** Find an API in the portal like a table: what it gives, who owns it, how fresh it is. Ask for
access for one application, and get a key with an end date and a limit. The owner sees who uses it, before changing it.

**Today.** [api/](../../api/README.md) answers one API, only on its own computer. The portal shows it, with an example that works. The page
*Give data to an app* proposes a new API as a file on a branch. Nobody can ask for a key yet.

| Step | What | The proof, without an account |
|---|---|---|
| 1 ✅ | [The design](data-api.md): the address, versions, how a key is kept, and what happens to the old version | the owner reads it; no code |
| 2 ✅ | One API, only reading: the numbers of the semantic layer. Published by a file in Git, with owner and version | the API, the portal and the dashboard give the same number |
| 3 | Keys: one per application, with an end date, behind [a switch that is off](data-api.md#the-switch). [First three things that need no key](data-api.md#in-which-order) | without a key, or with an old one, there is no data |
| 4 | Limits per key | above the limit there is no data, and the answer says when to try again |
| 5 | The APIs in the portal: [find one](../../portal/README.md) ✅, and ask for access | a request from *Give data to an app* ends in an answer |
| 6 | The owner sees which applications use an API, and how much; only an admin sees the people | calls of two applications are counted apart |
| 7 | A second version next to the first, with a last day for the old one | an application on the old version goes on until that day |

**The API answers only on its own computer** until applications have keys: before that it cannot know who asks.

**One thing the design must solve.** The portal's database [never holds a key](portal-database.md#what-goes-in-and-what-does-not). To
recognise the key of an application, something must remember it: [only a fingerprint](data-api.md#keys), from which nobody can get the key back.

**Waits for the owner:** who may read which data through an API. It can show more than today, so personal columns stay out until the owner
says otherwise.

## How sure this is

The parts "Today" were read in the code. The steps and their order are a judgment: no tool was tried, and no size was measured.
