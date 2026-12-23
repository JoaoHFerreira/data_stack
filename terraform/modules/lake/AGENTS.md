# AGENTS.md: terraform/modules/lake

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- One bucket with prefixes: it is what every chart and processor reads (`LAKE_BUCKET` and the URIs of the layers).
  Rights are given per prefix in `iam_workloads`, and expiry per prefix here. A layer can still move to its own bucket
  with `lake.layers.<layer>.uri` in the charts.
- `silver/`, `gold/`, `quality/`, `_cdc/` and `_runs/` never expire.
- Names and ARNs are calculated from inputs, never read back, so policies are known at plan time and can be tested.
- An object without an encryption header gets the key of the lake; a header with another key or method is denied. So a
  client must not set one.

## Gotchas

- The bucket for the access logs uses SSE-S3: S3 cannot deliver logs to a bucket with a KMS key.
- Overwritten and deleted objects stay as old versions for a while (`noncurrent_expiration_days`), in Delta tables
  too: `VACUUM` does not make the bucket smaller at once.
