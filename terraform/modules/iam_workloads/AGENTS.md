# AGENTS.md: terraform/modules/iam_workloads

What it makes, its inputs and its outputs: [README.md](README.md). Files, commands and conventions, the same for every
module: [../../AGENTS.md](../../AGENTS.md).

## Invariants

- `ListBucket` is limited to the prefixes of the role (`s3:prefix`), and the key of the lake can be used only through
  S3.
- No `Resource: "*"` and no `s3:*` (asserted by the tests).
- `write` includes deleting and `write_no_delete` does not; both include reading. A role that may not delete can still
  overwrite an object: it is the versions of the bucket that keep the old one.
- The default of `workloads` is what the tests check; AWS uses the map in [aws_stack](../aws_stack/main.tf). Change
  both.

## Gotchas

- A role with no prefix and no extra policy, such as `oltp-simulator`, gets no policy at all.
- A new prefix must also be a key of `prefixes` in [lake](../lake), or a validation refuses it.
