# syntax=docker/dockerfile:1.7
# cdc-applier: Debezium topics -> Delta Lake silver tables (delta-rs MERGE).
# Build context: the cdc/ folder.
#   docker build -f applier/Dockerfile -t cdc-applier:dev .
# Behind a TLS-intercepting proxy, pass its CA as a secret (never stored in a layer):
#   docker build --secret id=ca,src=/path/ca.crt --network host \
#     --build-arg HTTPS_PROXY=$HTTPS_PROXY -f applier/Dockerfile -t cdc-applier:dev .

FROM python:3.12-slim AS build
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install --no-cache-dir --root-user-action=ignore "uv==0.9.*"
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first (cached unless pyproject.toml / uv.lock change).
COPY applier/pyproject.toml applier/uv.lock ./
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --no-install-project

COPY applier/README.md ./
COPY applier/src ./src
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin applier
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001
WORKDIR /home/applier
LABEL org.opencontainers.image.title="cdc-applier" \
      org.opencontainers.image.description="Debezium CDC -> Delta Lake silver applier"
ENTRYPOINT ["cdc-applier"]
