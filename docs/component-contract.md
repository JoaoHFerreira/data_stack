# Component contract

Every component of the stack (each processor, `cdc/`, `oltp_simulator/`, `k8s/`,
`terraform/`, `airflow/`) is built, tested and shipped the same way, so that CI/CD
(`.github/`) treats them uniformly and a developer can work on any of them without
learning a new routine.

## Makefile targets

Each component folder has a `Makefile` with these targets. CI only ever calls
`make -C <component> <target>`.

| Target | Must | Needs |
|--------|------|-------|
| `make lint` | format check + linters (ruff/flake8/mypy for Python, `cargo fmt --check` + clippy pedantic for Rust, `helm lint`, `terraform fmt -check`/`validate`/tflint, ...) | nothing external |
| `make test-unit` | fast unit tests | **nothing external**: no database, no S3, no Docker, no network |
| `make test-integration` | integration / end-to-end tests | the services below, configured by env vars |
| `make image` | build the component's image(s) | Docker |
| `make test-image` | components with images: test the images `make image` built, same image variables; never build them; a missing image fails | Docker, and the services below if the tests use them |
| `make clean` | remove build outputs | |

Targets that do not apply to a component exist anyway and print `nothing to do` (e.g.
`make image` in `terraform/`). `test-image` is the exception: only a component with images needs
it (one whose images have no test of their own prints `nothing to do`).

A test of the image may be part of `test-integration` too and skip there when the image is not
built; `test-image` must run it and fail instead. CI runs `test-image` in the job that built the
images. CD and releases build the images once more, run it on
that build, and push only what it has run (`ci/scripts/test-images.sh`).

### Image variables

```
make image IMAGE_REGISTRY=ghcr.io/org/data-stack IMAGE_TAG=1.4.0
```

- Image reference: `${IMAGE_REGISTRY}/${IMAGE_NAME}:${IMAGE_TAG}`, or
  `${IMAGE_NAME}:${IMAGE_TAG}` when `IMAGE_REGISTRY` is empty (the default).
- `IMAGE_TAG` defaults to `dev`. `IMAGE_NAME` is fixed per image (`duckdb-bronze`,
  `spark-silver`, `cdc-applier`, ...).
- `make image` also accepts `DOCKER_BUILD_ARGS` (extra flags, e.g. `--cache-from`).
- Dockerfiles are registry-agnostic and build from the component folder as context.

## Integration test services

Integration tests read their services from these env vars; the defaults are the local
development values. In CI, `ci/scripts/test-services.sh` starts them with
docker compose (GitHub service containers cannot take the server flags below).

| Variable | Default |
|----------|---------|
| `TEST_PG_HOST` / `TEST_PG_PORT` | `localhost` / `5432` |
| `TEST_PG_USER` / `TEST_PG_PASSWORD` | `test` / `test` (superuser with REPLICATION) |
| `TEST_MYSQL_HOST` / `TEST_MYSQL_PORT` | `127.0.0.1` / `3306` |
| `TEST_MYSQL_USER` / `TEST_MYSQL_PASSWORD` | `test` / `test` (all privileges) |
| `TEST_S3_ENDPOINT` | unset: the tests start their own moto/MinIO; set: use this endpoint |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_REGION` | `test` / `test` / `us-east-1` for the test S3 |

Postgres runs with `wal_level=logical`; MySQL with `binlog_format=ROW`,
`binlog_row_image=FULL`, `gtid_mode=ON`, `enforce_gtid_consistency=ON`, `server-id=1`.
Each test suite creates and drops its own databases, prefixed with the component name.

## Credentials at run time

- S3: env vars for local MinIO, and the AWS default credential chain (IRSA / web identity
  on EKS) in the cloud: no static keys in the cloud.
- Databases: password from the env var named in the job file.
- Never in images, job files or pipeline YAML.

## Documentation

Each component has a `README.md` (for people, including a **Deployment requirements**
section: image, env vars, secrets, ports, CPU/memory, S3 actions and prefixes, database
privileges) and an `AGENTS.md` (for AI coding agents: layout, exact commands, invariants,
how to extend, gotchas).
