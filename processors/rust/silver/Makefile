# processors/rust/silver — targets from docs/component-contract.md
IMAGE_NAME        := rust-silver
IMAGE_REGISTRY    ?=
IMAGE_TAG         ?= dev
DOCKER_BUILD_ARGS ?=
IMAGE             := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/,)$(IMAGE_NAME):$(IMAGE_TAG)
CARGO             ?= cargo
CARGO_JOBS        ?=
JOBS              := $(if $(CARGO_JOBS),-j $(CARGO_JOBS),)
TARGET_DIR        := $(or $(CARGO_TARGET_DIR),$(CURDIR)/target)

.PHONY: lint test-unit test-integration image test-image image-present smoke clean

# `pedantic` and its exceptions live only in Cargo.toml [lints.clippy]: a command-line `-W` would override them.
lint:  ## rustfmt check + clippy pedantic (Cargo.toml [lints], clippy.toml) with warnings as errors
	$(CARGO) fmt --check
	$(CARGO) clippy $(JOBS) --all-targets --locked -- -D warnings

test-unit:  ## no S3, no Docker, no network: every step, rule, cast and mode on local temp dirs
	$(CARGO) test $(JOBS) --locked

test-integration:  ## S3 from TEST_S3_ENDPOINT, else a moto server on a free port (stopped after)
	TARGET_DIR=$(TARGET_DIR) CARGO="$(CARGO)" CARGO_JOBS="$(CARGO_JOBS)" ./tests/run_integration.sh

image:
	docker build $(DOCKER_BUILD_ARGS) -t $(IMAGE) .

test-image: image-present smoke  ## run $(IMAGE) on bronze files, local and S3 (--network host); a missing image fails
	IMAGE=$(IMAGE) TARGET_DIR=$(TARGET_DIR) ./tests/e2e_docker.sh

image-present:
	@docker image inspect $(IMAGE) >/dev/null 2>&1 || { echo "image $(IMAGE) not found: run 'make image' first" >&2; exit 1; }

smoke:  ## the image starts and validates a job (exit 2 on an invalid one)
	docker run --rm $(IMAGE) --version
	docker run --rm $(IMAGE) --job-json '{"version": 1}'; test $$? -eq 2

clean:
	$(CARGO) clean
	rm -rf out lake
