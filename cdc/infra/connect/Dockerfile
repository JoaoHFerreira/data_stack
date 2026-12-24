# syntax=docker/dockerfile:1.7
#
# Kafka Connect worker with the Debezium PostgreSQL and MySQL connectors.
#
# Why not quay.io/debezium/connect: Debezium publishes its images on quay.io only, which
# is not reachable from every build environment (it is blocked in ours). This image is
# built from two artefacts that are: the official Apache Kafka image on Docker Hub and
# the Debezium connector plugin archives on Maven Central, pinned by SHA-256.
#
# Build context: the cdc/ folder.
#   docker build -f infra/connect/Dockerfile -t cdc-connect:dev .
# Upgrade: change DEBEZIUM_VERSION and both checksums (`make -C cdc plugin-checksums`
# prints them). Keep KAFKA_VERSION equal to the Kafka version Debezium is built against
# (property version.kafka in io.debezium:debezium-build-parent).

ARG KAFKA_VERSION=4.4.0
ARG DEBEZIUM_VERSION=3.8.0.Final
# Keep the Strimzi version equal to the operator's (k8s/charts/kafka/Chart.yaml).
ARG STRIMZI_KAFKA_IMAGE=quay.io/strimzi/kafka:1.4.0-kafka-${KAFKA_VERSION}

# Not `ADD --checksum`: ADD cannot retry, and Maven Central rate-limits CI (see the script).
# Optional secret `ca`: CA certificate of a TLS-inspecting proxy.
FROM apache/kafka:${KAFKA_VERSION} AS plugins
ARG DEBEZIUM_VERSION
ARG DEBEZIUM_POSTGRES_SHA256=2c06bbc7e25dda9c7abcd260fff326896a8b6f54b7e7a77beb1867cd27649346
ARG DEBEZIUM_MYSQL_SHA256=0ab07ee41046a84dc5afd5f9741aedb1247f0f9eb0fd64b858ca7f4c7166c034
ARG MAVEN_REPO=https://repo1.maven.org/maven2
# Google's mirror of Maven Central; empty: no mirror
ARG MAVEN_MIRROR=https://maven-central.storage-download.googleapis.com/maven2
COPY infra/connect/fetch-plugin.sh /usr/local/bin/fetch-plugin
RUN --mount=type=secret,id=ca,required=false,mode=0444 \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; \
    mkdir /tmp/plugins \
 && for plugin in "postgres ${DEBEZIUM_POSTGRES_SHA256}" "mysql ${DEBEZIUM_MYSQL_SHA256}"; do \
      name="debezium-connector-${plugin%% *}"; \
      archive="${name}-${DEBEZIUM_VERSION}-plugin.tar.gz"; \
      file="io/debezium/${name}/${DEBEZIUM_VERSION}/${archive}"; \
      fetch-plugin "${MAVEN_REPO}/${file}" "${plugin##* }" "/tmp/plugins/${archive}" \
        "${MAVEN_MIRROR:+${MAVEN_MIRROR}/${file}}" || exit 1; \
    done

# `make image-strimzi` (--target strimzi): the same plugins for the Strimzi operator, which
# starts Connect with scripts that only its own Kafka image has.
FROM plugins AS unpacked
RUN mkdir /tmp/unpacked \
 && for archive in /tmp/plugins/*.tar.gz; do tar -xzf "$archive" -C /tmp/unpacked || exit 1; done

FROM ${STRIMZI_KAFKA_IMAGE} AS strimzi
ARG DEBEZIUM_VERSION
# Cruise Control balances the brokers of large clusters. We never start it, and it brings a Kafka of its own, older
# than KAFKA_VERSION, whose CRITICALs fail the scan.
USER root
RUN rm -r /opt/cruise-control
USER 1001
COPY --from=unpacked --chown=0:0 /tmp/unpacked/ /opt/kafka/plugins/
LABEL org.opencontainers.image.title="cdc-connect-strimzi" \
      org.opencontainers.image.description="Strimzi Kafka image with the Debezium ${DEBEZIUM_VERSION} PostgreSQL and MySQL connectors" \
      io.debezium.version="${DEBEZIUM_VERSION}"

FROM apache/kafka:${KAFKA_VERSION}
ARG KAFKA_VERSION
ARG DEBEZIUM_VERSION

USER root

# The upstream image lags Alpine security fixes (e.g. brotli-libs); Trivy fails CI on fixable CRITICALs.
RUN apk upgrade --no-cache

RUN --mount=type=bind,from=plugins,source=/tmp/plugins,target=/tmp/plugins \
    mkdir -p /opt/kafka/plugins \
 && for archive in /tmp/plugins/*.tar.gz; do tar -xzf "$archive" -C /opt/kafka/plugins || exit 1; done \
 && chown -R appuser:appuser /opt/kafka/plugins

COPY --chmod=0755 infra/connect/entrypoint.sh /opt/cdc/entrypoint.sh
COPY infra/connect/log4j2.yaml /opt/cdc/log4j2.yaml

USER appuser

ENV KAFKA_HEAP_OPTS="-Xms256m -Xmx512m" \
    KAFKA_LOG4J_OPTS="-Dlog4j2.configurationFile=/opt/cdc/log4j2.yaml" \
    CONNECT_PLUGIN_PATH=/opt/kafka/plugins

LABEL org.opencontainers.image.title="cdc-connect" \
      org.opencontainers.image.description="Kafka Connect ${KAFKA_VERSION} with Debezium ${DEBEZIUM_VERSION} PostgreSQL and MySQL connectors" \
      io.debezium.version="${DEBEZIUM_VERSION}"

EXPOSE 8083

# /__cacert_entrypoint.sh (from the Temurin base) imports extra CA certificates mounted
# under /certificates into the JVM trust store when USE_SYSTEM_CA_CERTS=1 (database TLS
# with a private CA).
ENTRYPOINT ["/__cacert_entrypoint.sh", "/opt/cdc/entrypoint.sh"]
