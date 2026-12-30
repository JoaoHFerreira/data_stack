# AGENTS.md: k8s/charts/trino

One Trino pod with read-only SQL on gold and on silver without personal columns, and the Job that registers the tables. Local only and optional.
Human docs: [README.md](README.md).

## Files

- `files/etc/`: Trino's configuration as the image reads it, mounted at `/etc/trino`. The only place for a setting
- `files/tables`, `files/register_tables.py`: **links** to [analytics/](../../../analytics/AGENTS.md); edit there
- `templates/trino.yaml`, `templates/register.yaml`, `templates/NOTES.txt`
- `values.yaml`, `values-local.yaml`, `values-aws.yaml` (`enabled: false`), `values.schema.json`, `tests/trino_test.yaml`

## Commands

```bash
make -C k8s deps && HELM_PLUGINS=k8s/.bin/helm-plugins k8s/.bin/helm unittest --strict k8s/charts/trino
make -C analytics test-integration    # after any change in files/etc or of the image
```

## Invariants

1. People only read. Only `catalog-register` may create and drop tables, and it may not write rows:
   `files/etc/access-control.json`, tested in `analytics/tests/integration`.
2. No password or key in `files/etc`: the S3 keys come from the environment (`lake-s3-credentials`).
3. Tables come from `analytics/tables`: gold, and silver without a personal column, because everybody who reaches Trino reads all
   its tables. Never a live table. `templates/register.yaml` leaves the others out and the Job refuses them: keep both. A column that is marked
   personal later takes its table out at the next upgrade. The Job drops a table that is not defined there, also one made by hand.
4. The user `portal` reads gold and silver only, `data-api` gold only, and their limits come from Trino (`resource-groups.json`, `session-property-config.json`);
   neither can raise them. Every other user has the limits Trino has by itself: a selector without a match would refuse
   the query, so the group `everybody` stays last. Tested in `analytics/tests/integration/test_portal_user.py`.
5. Nothing is installed on AWS, and Terraform installs it only when `releases.trino` is true.

## Gotchas

- Silver kept by CDC (`silver/sales`, `silver/operations`) is Delta. Registered as Parquet, it would show deleted and old rows too, without an
  error. Its definitions have `live: true`, which keeps them out, also without a personal column. To open them, Trino needs a catalog for Delta first ([design](../../../docs/detailed-todo/query-engine.md)).
- In `access-control.json` the first rule that fits decides. A rule for a user with no privileges still shows the names of the
  schemas; leaving the user out of the general rule (`(?!(portal|data-api)$).*`) hides them too.
- `/v1/info` answers 200 while Trino is still starting. The startup and readiness probes use the image's
  `health-check`, which reads the answer.
- `UseG1GC` is set by hand: with this little memory Java would choose a collector that stops all queries while it cleans.
- The image needs `/tmp` with permission to run files (it loads a native library from there) and `/data/trino` writable.
- The smaller image `trinodb/trino-core` has no Hive connector, so it cannot read the lake.
- The tag is written in `values.yaml` and `Chart.yaml` (`appVersion`); how to move to another one is in
  [k8s/README.md](../../README.md#upgrades).
- Helm prints `found symbolic link in path` for the links. It is information, not a problem.
- A file added to `files/etc` is mounted by itself, but two files with the same name in different folders would collide:
  a ConfigMap has no folders.
