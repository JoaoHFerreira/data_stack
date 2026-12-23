# cdc/ — targets from docs/component-contract.md (run from anywhere: make -C cdc <target>)
IMAGE_REGISTRY    ?=
IMAGE_TAG         ?= dev
DOCKER_BUILD_ARGS ?=
PREFIX            := $(if $(IMAGE_REGISTRY),$(IMAGE_REGISTRY)/,)
APPLIER_IMAGE     := $(PREFIX)cdc-applier:$(IMAGE_TAG)
CONNECT_IMAGE     := $(PREFIX)cdc-connect:$(IMAGE_TAG)
STRIMZI_IMAGE     := $(PREFIX)cdc-connect-strimzi:$(IMAGE_TAG)
UV                := uv run --quiet --project applier --all-groups
RUFF              := --config applier/pyproject.toml
PY_PATHS          := applier/src applier/tests connectors tests
PYTEST_ARGS       ?= -q -p no:cacheprovider
COMPOSE           := docker compose -f infra/docker-compose.yml
FLAKE8            := uvx --quiet --from flake8==7.3.0 --with flake8-cognitive-complexity==0.1.0 --with flake8-expression-complexity==0.0.11 flake8

.PHONY: lint test-unit test-integration image test-image image-connect image-applier image-strimzi infra-up infra-down plugin-checksums clean

lint:  ## ruff + mypy + shell/JSON syntax; nothing external
	$(UV) ruff check $(RUFF) $(PY_PATHS)
	$(UV) ruff format $(RUFF) --check $(PY_PATHS)
	$(FLAKE8) $(PY_PATHS)
	$(UV) mypy --config-file applier/pyproject.toml applier/src
	bash -n infra/connect/entrypoint.sh
	sh -n infra/connect/fetch-plugin.sh
	for f in connectors/templates/*.json; do python3 -m json.tool $$f > /dev/null || exit 1; done

test-unit:  ## parsing, dedup/ordering, merge planning, Delta semantics on a temp dir, config, connector rendering
	$(UV) pytest $(PYTEST_ARGS) applier/tests/unit connectors/tests

# Kafka + Connect are started from infra/docker-compose.yml when not reachable (and stopped
# afterwards); Postgres/MySQL from TEST_PG_* / TEST_MYSQL_*; S3 from TEST_S3_ENDPOINT or moto.
# The two images it runs; cdc-connect-strimzi is tested in a cluster, by e2e/cdc.
test-integration: image-connect image-applier
	CDC_APPLIER_IMAGE=$(APPLIER_IMAGE) IMAGE_PREFIX=$(PREFIX) IMAGE_TAG=$(IMAGE_TAG) \
	  $(UV) pytest $(PYTEST_ARGS) -s tests/integration --ignore=tests/integration/test_images.py

# Strimzi last: its base is on quay.io, which some networks block, and the others are built by then.
image: image-connect image-applier image-strimzi  ## every image CI publishes; build context: this folder

# Each of the three images: the applier applies recorded changes, Connect offers both connectors (a Kafka of the
# compose file is started when none listens), the Strimzi image loads them. S3 from TEST_S3_ENDPOINT or moto.
test-image:  ## run the three built images (build them first with `make image`); a missing image fails
	REQUIRE_IMAGE=1 CDC_APPLIER_IMAGE=$(APPLIER_IMAGE) CDC_CONNECT_IMAGE=$(CONNECT_IMAGE) \
	  CDC_STRIMZI_IMAGE=$(STRIMZI_IMAGE) $(UV) pytest $(PYTEST_ARGS) tests/integration/test_images.py

image-connect:
	docker build $(DOCKER_BUILD_ARGS) -f infra/connect/Dockerfile -t $(CONNECT_IMAGE) .

image-applier:
	docker build $(DOCKER_BUILD_ARGS) -f applier/Dockerfile -t $(APPLIER_IMAGE) .

image-strimzi:  ## cdc-connect-strimzi: the Connect image that the kafka chart runs; also called by e2e/cdc
	docker build $(DOCKER_BUILD_ARGS) -f infra/connect/Dockerfile --target strimzi -t $(STRIMZI_IMAGE) .

infra-up:  ## local Kafka + Connect (docker compose ... --profile ui adds Kafka UI on :18080)
	IMAGE_PREFIX=$(PREFIX) IMAGE_TAG=$(IMAGE_TAG) $(COMPOSE) up -d --wait kafka connect

infra-down:
	$(COMPOSE) --profile ui --profile applier down -v

plugin-checksums:  ## SHA-256 of the Debezium plugin archives, for infra/connect/Dockerfile
	@v=$$(sed -n 's/^ARG DEBEZIUM_VERSION=//p' infra/connect/Dockerfile); for c in postgres mysql; do \
	  printf '%s ' $$c; curl -sSfL https://repo1.maven.org/maven2/io/debezium/debezium-connector-$$c/$$v/debezium-connector-$$c-$$v-plugin.tar.gz | sha256sum; done

clean:
	rm -rf applier/.venv applier/dist applier/build .pytest_cache .mypy_cache .ruff_cache applier/.mypy_cache applier/.ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
