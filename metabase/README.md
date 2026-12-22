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

The application database is also published on port 5433. No data source is set up: add the
databases to query in Metabase's admin pages. Inside the container, `localhost` is the container
itself, not your machine.

The passwords in the file are for local use only. Do not expose this setup to a network you do
not trust.
