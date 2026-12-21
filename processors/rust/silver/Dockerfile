# syntax=docker/dockerfile:1.7
# rust-silver: curate a bronze Parquet dataset into silver (local disk or S3).
# Build from this folder:   docker build -t rust-silver:dev .     (or: make image)
# Behind a TLS-intercepting proxy, pass its CA as a secret (never stored in a layer):
#   docker build --secret id=ca,src=/path/ca.crt --network host \
#     --build-arg HTTPS_PROXY=$HTTPS_PROXY -t rust-silver:dev .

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
 && rm -rf src target/release/.fingerprint/rust-silver-* target/release/deps/rust_silver-* target/release/deps/librust_silver-*

# 2. The crate itself.
COPY src ./src
RUN --mount=type=secret,id=ca,required=false \
    --mount=type=cache,target=/usr/local/cargo/registry \
    if [ -f /run/secrets/ca ]; then export CARGO_HTTP_CAINFO=/run/secrets/ca; fi; \
    cargo build --release --locked ${BUILD_JOBS:+-j $BUILD_JOBS} \
 && cp target/release/rust-silver /rust-silver

# Runtime: glibc + libgcc + CA certificates, no shell, non-root (uid 65532).
FROM gcr.io/distroless/cc-debian12:nonroot
COPY --from=build /rust-silver /usr/local/bin/rust-silver
USER 65532:65532
WORKDIR /home/nonroot
ENTRYPOINT ["/usr/local/bin/rust-silver"]
