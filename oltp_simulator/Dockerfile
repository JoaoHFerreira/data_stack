# syntax=docker/dockerfile:1.7
# oltp-simulator image: `oltp-sim` CLI (schema / seed / simulate / stats).
# Registry-agnostic: tag it as <registry>/oltp-simulator:<tag> (see `make image`).
#
# Behind a TLS-intercepting proxy, pass the proxy CA as an optional BuildKit secret:
#   docker build --secret id=extra_ca,src=/path/to/ca.crt --build-arg HTTPS_PROXY=... .
ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
      cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.crt; \
      export SSL_CERT_FILE=/tmp/ca.crt PIP_CERT=/tmp/ca.crt; \
    fi; \
    pip install --no-cache-dir "uv>=0.5,<1" && \
    uv sync --frozen --no-dev --no-editable

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="oltp-simulator" \
      org.opencontainers.image.description="OLTP source simulator: PostgreSQL commerce + MySQL operations, fake data and CDC-friendly workload"
RUN useradd --create-home --uid 10001 oltp
COPY --from=build /opt/venv /opt/venv
COPY config /app/config
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 OLTP_SIM_CONFIG=/app/config/simulator.yaml
WORKDIR /app
USER 10001
ENTRYPOINT ["oltp-sim"]
CMD ["--help"]
