# syntax=docker/dockerfile:1.7
# duckdb-bronze: extract a PostgreSQL/MySQL table or query to Parquet (local or S3).
# Build from this folder:  docker build -t duckdb-bronze:dev .
# Behind a TLS-intercepting proxy, pass its CA as a secret (never stored in a layer):
#   docker build --secret id=ca,src=/path/ca.crt --network host \
#     --build-arg HTTPS_PROXY=$HTTPS_PROXY -t duckdb-bronze:dev .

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
    uv sync --frozen --no-dev --group extensions --no-install-project

COPY README.md ./
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --group extensions --no-editable

# Bake the signed extensions in: the runtime never downloads anything.
RUN /app/.venv/bin/duckdb-bronze-extensions install --source pypi --dir /opt/duckdb-extensions \
 && /app/.venv/bin/duckdb-bronze-extensions verify --dir /opt/duckdb-extensions

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin bronze
COPY --from=build /app/.venv /app/.venv
COPY --from=build /opt/duckdb-extensions /opt/duckdb-extensions
ENV PATH=/app/.venv/bin:$PATH \
    DUCKDB_BRONZE_EXTENSION_DIR=/opt/duckdb-extensions \
    PYTHONUNBUFFERED=1
USER 10001
WORKDIR /home/bronze
ENTRYPOINT ["duckdb-bronze"]
