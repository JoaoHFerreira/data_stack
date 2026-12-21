# syntax=docker/dockerfile:1.7
# spark-silver: curate a bronze Parquet dataset into silver (local disk or S3)
# with PySpark in local mode (SILVER_JOB_SPEC.md). Registry-agnostic; build from this folder:
#   docker build -t spark-silver:dev .            (or: make image)
# Behind a TLS-intercepting proxy, pass its CA as a BuildKit secret (never stored in a layer):
#   docker build --network host --build-arg HTTPS_PROXY=$HTTPS_PROXY \
#     --secret id=ca,src=/path/ca.crt -t spark-silver:dev .
# Everything is downloaded at build time; the container never downloads at run time.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG JRE_IMAGE=eclipse-temurin:21-jre-noble

FROM ${JRE_IMAGE} AS jre

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
RUN python -m venv /opt/venv
WORKDIR /src

# Python dependencies first (pyspark is ~450 MB: keep this layer cached).
COPY requirements.txt ./
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    /opt/venv/bin/pip install -r requirements.txt

# hadoop-aws + AWS SDK bundle, pinned by sha256 in jars.lock.
COPY jars.lock ./
COPY scripts/fetch_jars.py scripts/
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    python scripts/fetch_jars.py --lock jars.lock --dest /opt/spark-silver/jars

COPY pyproject.toml README.md ./
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    /opt/venv/bin/pip install --no-deps . \
 && /opt/venv/bin/spark-silver --version

# Derby is only Hive metastore storage, unused without enableHiveSupport; the bundled
# 10.16.1.1 has CVE-2022-46337 (CRITICAL) and no fixed release on the 10.16 line in pyspark.
RUN rm -f /opt/venv/lib/python3.12/site-packages/pyspark/jars/derby-*.jar

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="spark-silver" \
      org.opencontainers.image.description="Silver processor: bronze Parquet -> curated silver Parquet with PySpark (SILVER_JOB_SPEC.md v1)"
COPY --from=jre /opt/java/openjdk /opt/java/openjdk
COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/spark-silver/jars /opt/spark-silver/jars
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin silver
ENV JAVA_HOME=/opt/java/openjdk \
    PATH=/opt/venv/bin:/opt/java/openjdk/bin:$PATH \
    SPARK_SILVER_JARS=/opt/spark-silver/jars \
    PYTHONUNBUFFERED=1 \
    PYSPARK_PYTHON=/opt/venv/bin/python
USER 10001
WORKDIR /home/silver
ENTRYPOINT ["spark-silver"]
