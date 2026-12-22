# AGENTS.md: metabase/

Instructions for AI coding agents. Human docs: [README.md](README.md). The platform's Metabase is
the chart: [k8s/charts/metabase/AGENTS.md](../k8s/charts/metabase/AGENTS.md).

## Check a change

```bash
docker compose -f metabase/docker-compose.yml config --quiet
```

This folder is not a component: it has no Makefile and CI does not start it. A change here runs the
`ci` component, whose `tests/test_metabase_version.py` compares the image with the chart's:

```bash
make -C ci test-unit
```

## Invariants

- Local development only: nothing deploys this file.
- Its passwords are development values. Never put a real one here.

## Gotchas

- Ports 3000 and 5433 must be free. A `kubectl port-forward` to the chart's Metabase also uses
  3000.
- The container names are fixed, so only one copy runs per Docker host.
- The data lives in a Compose volume: `down -v` deletes it.

## Also check

The chart's image version ([values.yaml](../k8s/charts/metabase/values.yaml),
[Chart.yaml](../k8s/charts/metabase/Chart.yaml)) when you change the version here, and the
[upgrade note](README.md#upgrade): the older version cannot read the migrated database.
