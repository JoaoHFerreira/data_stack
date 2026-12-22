"""Policy test: the Compose file and the Helm chart run one Metabase, pinned to a fixed tag.

Dependabot updates the two files in separate pull requests, and nothing else in CI compares them.
"""

import re

import pytest
import yaml
from changed_components import ChangeDetector
from conftest import ROOT
from registry import load as load_registry

CHART = ROOT / "k8s" / "charts" / "metabase"
COMPOSE = ROOT / "metabase" / "docker-compose.yml"
# Open source releases only. A tag ending in `.x`, or `latest`, moves with every patch release.
FIXED_TAG = re.compile(r"v0\.\d+\.\d+(\.\d+)?")


def load(path):
    return yaml.safe_load(path.read_text())


def compose_image() -> str:
    return load(COMPOSE)["services"]["metabase"]["image"]


def chart_image() -> str:
    image = load(CHART / "values.yaml")["image"]
    return f"{image['repository']}:{image['tag']}"


def test_compose_and_chart_run_the_same_image():
    assert compose_image() == chart_image(), (
        "metabase/docker-compose.yml and k8s/charts/metabase/values.yaml differ: change both in one pull "
        "request (k8s/charts/metabase/AGENTS.md)"
    )


def test_chart_app_version_is_the_image_tag():
    assert load(CHART / "Chart.yaml")["appVersion"] == load(CHART / "values.yaml")["image"]["tag"]


@pytest.mark.parametrize("environment", ["local", "aws"])
def test_environments_do_not_override_the_image(environment):
    overrides = load(CHART / f"values-{environment}.yaml").get("image", {})
    assert not {"repository", "tag", "digest"} & set(overrides)


def test_the_tag_is_a_fixed_release():
    tag = compose_image().rpartition(":")[2]
    assert FIXED_TAG.fullmatch(tag), f"{tag} is not a fixed open source release tag such as v0.1.2.3"


@pytest.mark.parametrize("tag", ["v0.66.0.x", "v0.66.x", "latest", "v0.66.0.9-beta", "v1.66.1.1"])
def test_moving_beta_and_enterprise_tags_are_refused(tag):
    assert not FIXED_TAG.fullmatch(tag)


@pytest.mark.parametrize(
    "changed",
    [COMPOSE, CHART / "values.yaml", CHART / "Chart.yaml"],
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_a_change_to_one_file_alone_runs_this_test(changed):
    """A Dependabot pull request touches one file: CI has to run the `ci` component for it."""
    detector = ChangeDetector(load_registry(), ROOT)
    path = changed.relative_to(ROOT).as_posix()
    assert "ci" in detector.detect([path]).components
