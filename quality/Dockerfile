# syntax=docker/dockerfile:1.7
# quality-checks: dbt tests on finished tables of the lake, and a file with what they found.
# Build from this folder:  docker build -t quality-checks:dev .
# Behind a TLS-intercepting proxy, pass its CA as a secret (never stored in a layer):
#   docker build --secret id=ca,src=/path/ca.crt --network host \
#     --build-arg HTTPS_PROXY=$HTTPS_PROXY -t quality-checks:dev .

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
 && /app/.venv/bin/quality-checks --version

FROM python:3.12-slim
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin quality
COPY --from=build /app/.venv /app/.venv
# The checks. dbt writes nothing here: its files go to a folder in /tmp that is deleted at the end.
COPY dbt_project.yml profiles.yml /app/quality/
COPY tables /app/quality/tables
COPY checks /app/quality/checks
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
USER 10001
WORKDIR /app/quality
ENTRYPOINT ["quality-checks"]
