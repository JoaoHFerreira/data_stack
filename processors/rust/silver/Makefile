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

# `-W clippy::pedantic` on the command line overrides the allows in Cargo.toml [lints.clippy],
# so they are repeated here; the reason for each one is next to it in Cargo.toml.
CLIPPY_ALLOW      := -A clippy::missing_errors_doc -A clippy::missing_panics_doc \
                     -A clippy::must_use_candidate -A clippy::cast_precision_loss

.PHONY: lint test-unit test-integration image smoke clean

lint:  ## rustfmt check + clippy pedantic (Cargo.toml [lints], clippy.toml) with warnings as errors
	$(CARGO) fmt --check
	$(CARGO) clippy $(JOBS) --all-targets --locked -- -D warnings -W clippy::pedantic $(CLIPPY_ALLOW)

test-unit:  ## no S3, no Docker, no network: every step, rule, cast and mode on local temp dirs
	$(CARGO) test $(JOBS) --locked

test-integration:  ## S3 from TEST_S3_ENDPOINT, else a moto server on a free port (stopped after)
	TARGET_DIR=$(TARGET_DIR) CARGO="$(CARGO)" CARGO_JOBS="$(CARGO_JOBS)" ./tests/run_integration.sh

image:
	docker build $(DOCKER_BUILD_ARGS) -t $(IMAGE) .

smoke:  ## the image starts and validates a job (exit 2 on an invalid one)
	docker run --rm $(IMAGE) --version
	docker run --rm $(IMAGE) --job-json '{"version": 1}'; test $$? -eq 2

clean:
	$(CARGO) clean
	rm -rf out lake
