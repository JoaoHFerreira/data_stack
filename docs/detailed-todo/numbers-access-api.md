# One meaning per number, access by role, and data for applications

**Status: a proposal; nothing here is built, and the order is not decided.** The owner asked on 29 December 2026 to attach three
concepts to the plan: a semantic layer, access by role in the portal (RBAC), and APIs as products. All three were in the plan
already, under other names and without steps. This page gives each one a name, a place and steps.

| Concept | In plain words | Where it is in the plan |
|---|---|---|
| **Semantic layer** | each important number is defined once, and every tool uses that definition | [roadmap, chapter 4](../ROADMAP.md#chapter-4-usable-data), "Shared metric definitions"; [E3](self-service.md#e-use-it) |
| **Access by role** | the portal knows who you are, and your role decides what you see and may do | [roadmap, chapter 5](../ROADMAP.md#chapter-5-controlled-access); [A1, A2 and A5](self-service.md#a-people-and-access); [step 13](portal-connections.md#last-needs-a-design-or-does-not-exist-yet), with its [tables](portal-database.md) |
| **API as a product** | an application gets data from an address that has an owner, a description, a version and limits | [roadmap, chapter 5](../ROADMAP.md#chapter-5-controlled-access), "Data API"; [E4](self-service.md#e-use-it); [step 17](portal-connections.md#last-needs-a-design-or-does-not-exist-yet) |

## The proposed order

```mermaid
flowchart LR
  G[(gold tables)] --> N["1. semantic layer:<br/>what a number means"]
  N --> D[dashboards and portal]
  R["2. sign-in and roles:<br/>who may see it"] --> D
  N --> A["3. API as a product"]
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
- Each card of the [dashboard](../../analytics/dashboards/commerce/sales_and_deliveries.yaml) carries its own formula. The one of
  the share on time is written twice.
- The portal's *Ask this table* only adds up. It refuses averages and shares, because the average of averages is wrong
  ([questions.py](../../portal/server/src/portal_server/questions.py)). So the share on time cannot be asked there.

**The idea.** One small file per number, next to the [table descriptions](../../analytics/README.md). It names the table, the
formula, the columns by which the number may be split, the rule it follows and its owner. For example, not a decided format:

```yaml
name: on_time_share
title: Share on time
table: gold/commerce/delivery_performance
# as docs/business-rules.md defines it, written as in the dashboard: whole numbers would divide to 0
formula: CAST(sum(on_time) AS double) / nullif(sum(on_time) + sum(late), 0)
split_by: [month, warehouse_code, carrier]
rule: docs/business-rules.md#delivery_performance-one-row-per-month-warehouse-and-carrier
owner: data-team
```

`business-rules.md` stays the place where the owner decides what a number means; the file is how a program reads it.

| Step | What | The proof, without an account |
|---|---|---|
| 1 | First a comparison on half a page: the share on time in a file of our own, in dbt's semantic layer and in Metabase's metrics. Then the format, a check of it, and this first number | CI refuses a file with an unknown table or column, or without an owner or rule |
| 2 | Dashboards take a number by its name; the two copies of the formula go | the published SQL gives the same results as before, on the Trino of the tests. [Lineage](../../lineage/README.md) of the dashboard still finds its columns |
| 3 | The portal shows the numbers of a table, with meaning and owner | the page of the table, from the real files |
| 4 | *Ask this table* can use them | the portal and the dashboard give the same share for the same carrier |
| 5 | The other numbers of the dashboard: net sales, orders, average order value | the same comparison. An amount without its currency is refused |

**Our own files, or a tool?** dbt, which we use for tests, has a semantic layer, and Metabase, which shows our dashboard, has
metrics. Our own files are the proposal, because we have few numbers on a few tables, and the portal and lineage already read
files of this kind. That is a judgment: nothing was tried. So step 1 compares them before the format is fixed, because each
further file makes a change dearer. If there are ever many numbers over several tables, compare again: we would be writing a
tool ourselves.

**Waits for the owner:** a yes to the order. A new number, or another meaning of one, is always the owner's.

## 2. Sign-in and roles

**What a person can do afterwards.** Sign in with the account of the company, see their name, and see only what their role
allows. Somebody without access asks for a table and gets a yes or a no, with an end date.

**Today.** The portal has no sign-in and listens only to its own computer. "I am a" is a choice that anybody can change. Four roles are
designed: *reader*, *builder*, *approver* and *admin*, each for one domain or for all ([the tables](portal-database.md#the-tables)).

| Step | What | The proof, without an account |
|---|---|---|
| 1 | A sign-in connector for OpenID Connect, a standard that Google, Microsoft and most others speak | against a stand-in on kind. A wrong, old or foreign token is refused |
| 2 | The portal's first database, with people and roles (13a), its password and its backup | a role given to somebody is there after a restart; the backup is read back |
| 3 | The check of the role on **every** address of the server | a test goes through all addresses, with each role and with nobody signed in |
| 4 | Who asked for what, and who looked at what (13b) | the name in *Requests*. No row and no value is kept |
| 5 | Ask for a table, answer, and let it end (13c) | nobody says yes to themselves; on the day after the end the table is closed |

Saving a half-filled form (13d) comes later. **Until step 3 is built, the server answers only on its own computer**: after step 1 it
knows who somebody is, but not what they may do.

**The stand-in is not a choice of product.** The advice stays to use the [sign-in that the company has](self-service.md#what-the-owner-decides)
and not to run our own. Keycloak, a free sign-in server, may play that company in the tests on kind, and nowhere else.

**What this does not do.** The roles are for the portal. Trino, Metabase and Airflow keep their own users, so a person with a
password there still sees what that user sees (A1, A3 and A4 in [self-service.md](self-service.md#a-people-and-access)).

**Waits for the owner:** [question 8](../QUESTIONS.md#needs-some-thought). Step 1 can be built and tried before the company's
sign-in is known, but like everything here only after a yes to the order. Connecting the real sign-in stays with the owner: it needs an
account there and a secret.

## 3. API as a product

**What a person can do afterwards.** Find an API in the portal like a table: what it gives, who owns it, how fresh it is. Ask for
access for one application, and get a key with an end date and a limit. The owner sees who uses it, before changing it.

**Today.** The page *Give data to an app* collects the choices and shows an example call. Nothing answers at that address.

| Step | What | The proof, without an account |
|---|---|---|
| 1 | The design: the address, versions, how a key is kept, and what happens to the old version | the owner reads it; no code |
| 2 | One API, only reading: the numbers of the semantic layer. Published by a file in Git, with owner and version | the API, the portal and the dashboard give the same number |
| 3 | Keys: one per application, with an end date | without a key, or with an old one, there is no data |
| 4 | Limits per key | above the limit there is no data, and the answer says when to try again |
| 5 | The APIs in the portal: find one and ask for access | a request from *Give data to an app* ends in an answer |
| 6 | The owner sees who uses an API, and how much | calls of two applications are counted apart |
| 7 | A second version next to the first, with a last day for the old one | an application on the old version goes on until that day |

**Until step 3 is built, the API answers only on its own computer**: before that it cannot know who asks.

**One thing the design must solve.** The portal's database [never holds a key](portal-database.md#what-goes-in-and-what-does-not). To
recognise the key of an application, something must remember it: at most a fingerprint from which nobody can get the key back.

**Waits for the owner:** who may read which data through an API. It can show more than today, so personal columns stay out until the owner
says otherwise.

## How sure this is

The parts "Today" were read in the code. The steps and their order are a judgment: no tool was tried, and no size was measured.
