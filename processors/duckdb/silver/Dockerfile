# syntax=docker/dockerfile:1.7
# duckdb-silver: curate a bronze Parquet dataset into silver (local disk or S3).
# Build from this folder:  docker build -t duckdb-silver:dev .
# Behind a TLS-intercepting proxy, pass its CA as a secret (never stored in a layer):
#   docker build --secret id=ca,src=/path/ca.crt --network host \
#     --build-arg HTTPS_PROXY=$HTTPS_PROXY -t duckdb-silver:dev .
# Registry-agnostic: tag/push as <registry>/duckdb-silver:<tag> (see Makefile).

FROM python:3.12-slim AS build
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install --no-cache-dir --root-user-action=ignore "uv==0.9.*"
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first (cached unless pyproject.toml / uv.lock change).
COPY pyproject.toml uv.lock ./
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --no-install-project

COPY README.md ./
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --no-editable \
 && /app/.venv/bin/duckdb-silver --version

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin silver \
 && mkdir -p /tmp/duckdb && chown 10001 /tmp/duckdb
COPY --from=build /app/.venv /app/.venv
# DuckDB needs no extension: all I/O is pyarrow (S3 client compiled in), so nothing is
# downloaded at run time. Spill directory for large deduplications/merges: /tmp/duckdb.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
USER 10001
WORKDIR /home/silver
ENTRYPOINT ["duckdb-silver"]
