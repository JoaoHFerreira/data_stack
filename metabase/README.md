# metabase/: Metabase with Docker Compose

Metabase (BI) and its application database on your machine, without Kubernetes.

| You want | Use |
|---|---|
| to try questions and dashboards on your laptop | this Compose file |
| Metabase as part of the platform (kind or EKS), installed with the rest | the [Helm chart](../k8s/charts/metabase/README.md), or Terraform, which can install it |

The two are separate: they do not share questions, dashboards or users.

## Run

From the repository root:

```bash
docker compose -f metabase/docker-compose.yml up -d     # http://localhost:3000
docker compose -f metabase/docker-compose.yml logs -f metabase
docker compose -f metabase/docker-compose.yml down      # keeps the data
docker compose -f metabase/docker-compose.yml down -v   # also deletes questions, dashboards, users
```

## Upgrade

A newer Metabase migrates its application database when it starts, so `up -d` after the image tag
changed is the upgrade. Back up first: **the older version cannot run on the migrated database**,
and the only way back is this backup. From the repository root, before you update the file:

```bash
docker compose -f metabase/docker-compose.yml stop metabase
docker compose -f metabase/docker-compose.yml exec -T postgres pg_dump -U metabase -Fc metabase > metabase.dump
```

Then update and run `up -d`. To go back, restore the previous image tag in the file and replace
the database with the backup:

```bash
docker compose -f metabase/docker-compose.yml stop metabase
docker compose -f metabase/docker-compose.yml exec -T postgres dropdb -U metabase --maintenance-db=postgres metabase
docker compose -f metabase/docker-compose.yml exec -T postgres createdb -U metabase --maintenance-db=postgres metabase
docker compose -f metabase/docker-compose.yml exec -T postgres pg_restore -U metabase -d metabase --exit-on-error < metabase.dump
docker compose -f metabase/docker-compose.yml up -d
```

The file once used `v0.66.0.x`, which was a beta build (`v0.66.0.9-beta`). A database it created
upgrades the same way.

Do not rely on Metabase's `migrate down`: from v0.66 to v0.56 it reports success, and the older
version then fails to open questions saved before the upgrade.

The application database is also published on port 5433. No data source is set up: add the
databases to query in Metabase's admin pages. Inside the container, `localhost` is the container
itself, not your machine.

The passwords in the file are for local use only. Do not expose this setup to a network you do
not trust.
