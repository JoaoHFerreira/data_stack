# syntax=docker/dockerfile:1.7
# rust-bronze: stream a PostgreSQL/MySQL table or query to Parquet (local disk or S3).
# Build from this folder:   docker build -t rust-bronze:dev .     (or: make image)
# Behind a TLS-intercepting proxy, pass its CA as a secret (never stored in a layer):
#   docker build --secret id=ca,src=/path/ca.crt --network host \
#     --build-arg HTTPS_PROXY=$HTTPS_PROXY -t rust-bronze:dev .

ARG RUST_VERSION=1.97
FROM rust:${RUST_VERSION}-slim-bookworm AS build
# (not CARGO_BUILD_JOBS: cargo reads that env var and rejects an empty value)
ARG BUILD_JOBS=
ENV CARGO_TERM_COLOR=never CARGO_INCREMENTAL=0
WORKDIR /src

# 1. Dependencies only (cached unless Cargo.toml / Cargo.lock change).
COPY Cargo.toml Cargo.lock ./
RUN mkdir -p src && echo 'fn main() {}' > src/main.rs && touch src/lib.rs
RUN --mount=type=secret,id=ca,required=false \
    --mount=type=cache,target=/usr/local/cargo/registry \
    if [ -f /run/secrets/ca ]; then export CARGO_HTTP_CAINFO=/run/secrets/ca; fi; \
    cargo build --release --locked ${BUILD_JOBS:+-j $BUILD_JOBS} \
 && rm -rf src target/release/.fingerprint/rust-bronze-* target/release/deps/rust_bronze-* target/release/deps/librust_bronze-*

# 2. The crate itself.
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    --mount=type=cache,target=/usr/local/cargo/registry \
    if [ -f /run/secrets/ca ]; then export CARGO_HTTP_CAINFO=/run/secrets/ca; fi; \
    cargo build --release --locked ${BUILD_JOBS:+-j $BUILD_JOBS} \
 && cp target/release/rust-bronze /rust-bronze

# Runtime: glibc + libgcc + CA certificates, no shell, non-root (uid 65532).
FROM gcr.io/distroless/cc-debian12:nonroot
COPY --from=build /rust-bronze /usr/local/bin/rust-bronze
USER 65532:65532
WORKDIR /home/nonroot
ENTRYPOINT ["/usr/local/bin/rust-bronze"]
