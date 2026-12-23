"""Every image of ours that a chart or Terraform names must be one that CI builds and publishes.

A name that only the deployment knows is never built: the pod cannot start, and nothing says so
before the first deployment.
"""

import re
import subprocess

import pytest
import yaml
from conftest import ROOT
from registry import load

CHARTS = ROOT / "k8s/charts"
PLATFORM = ROOT / "terraform/modules/platform/main.tf"
REGISTRY_VARIABLES = ROOT / "terraform/modules/registry/variables.tf"
RUNTIME_CONTRACT = ROOT / "k8s/RUNTIME_CONTRACT.md"
PUBLISHED = {image for component in load().enabled() for image in component.images}
# Started by hand for one processor image; Terraform does not install it.
NOT_DEPLOYED = {"processor-job"}


def our_image(reference):
    """The name in a reference to our registry, else None.

    Ours have no registry (`global.imageRegistry` adds it, `kind load` needs none) or an ECR one.
    """
    registry, _, name = str(reference).rpartition("/")
    if registry and ".dkr.ecr." not in registry:
        return None
    return re.split("[:@]", name)[0] or None


def references(values):
    """Image references in chart values: `{registry, repository}` or a string under a key `image`."""
    if isinstance(values, list):
        for item in values:
            yield from references(item)
        return
    if not isinstance(values, dict):
        return
    if values.get("repository"):
        # As "ds.image": no registry key is Docker Hub, an empty one is ours.
        yield "/".join(filter(None, [values.get("registry", "docker.io"), values["repository"]]))
    for key, value in values.items():
        if key == "image" and isinstance(value, str):
            yield value
        else:
            yield from references(value)


def chart_images(chart):
    found = set()
    for file in chart.glob("values*.yaml"):
        found.update(references(yaml.safe_load(file.read_text())))
    for file in chart.glob("templates/**/*.yaml"):  # names written into a template
        found.update(re.findall(r"^\s*(?:- )?image:\s*[\"']?([\w./:@-]+)[\"']?\s*$", file.read_text(), re.M))
    return {name for name in map(our_image, found) if name}


def quoted_names(file, block):
    """The strings of the list that the regular expression `block` captures in a Terraform file."""
    match = re.search(block, file.read_text(), re.S)
    assert match, f"{file.relative_to(ROOT)}: the list of images is written in another way; update this test"
    return set(re.findall(r'"([^"]+)"', match[1]))


def charts():
    return sorted(file.parent for file in CHARTS.glob("*/Chart.yaml"))


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        ("cdc-applier:dev", "cdc-applier"),
        ("cdc-applier", "cdc-applier"),
        ("1.dkr.ecr.eu-west-1.amazonaws.com/data-stack-dev/cdc-applier:1.0", "cdc-applier"),
        ("1.dkr.ecr.eu-west-1.amazonaws.com/data-stack-dev/cdc-applier@sha256:0a", "cdc-applier"),
        ("docker.io/postgres:16", None),
        ("quay.io/strimzi/kafka:1.4.0", None),
        ("", None),
    ],
)
def test_our_image(reference, expected):
    assert our_image(reference) == expected


def test_chart_images_reads_values_and_templates(tmp_path):
    (tmp_path / "templates").mkdir()
    (tmp_path / "values.yaml").write_text(
        "image: {registry: '', repository: from-values}\n"
        "database: {image: {repository: postgres}}\n"
        "build: {output: {image: 'from-string:dev'}}\n"
        "items: [{image: {registry: '', repository: from-list}}]\n"
    )
    (tmp_path / "templates/pod.yaml").write_text(
        'containers:\n  - image: from-template:1\n    x: 1\n  - image: {{ include "ds.image" . }}\n'
    )
    assert chart_images(tmp_path) == {"from-values", "from-string", "from-list", "from-template"}


@pytest.mark.parametrize("chart", charts(), ids=lambda chart: chart.name)
def test_ci_publishes_the_images_of_the_charts(chart):
    missing = chart_images(chart) - PUBLISHED
    assert not missing, f"{chart.name} runs {sorted(missing)}, which CI does not build (ci/components.toml)"


def test_terraform_creates_a_repository_for_every_published_image():
    repositories = quoted_names(REGISTRY_VARIABLES, r'variable "images" \{.*?default\s*=\s*\[(.*?)\]')
    assert repositories == PUBLISHED


def test_terraform_pins_the_tag_of_every_image_it_deploys():
    """An image that is not in this list keeps the placeholder tag of the chart's values."""
    pinned = quoted_names(PLATFORM, r"tags = \{\s*for name in \[(.*?)\]")
    deployed = {name for chart in charts() if chart.name not in NOT_DEPLOYED for name in chart_images(chart)}
    assert pinned == deployed


def test_runtime_contract_names_every_published_image():
    section = re.search(r"^## 8\. Images\n(.*?)^## ", RUNTIME_CONTRACT.read_text(), re.S | re.M)[1]
    assert set(re.findall(r"`([a-z0-9-]+)`", section)) >= PUBLISHED


@pytest.mark.parametrize("component", [c for c in load().enabled() if c.images], ids=lambda c: c.name)
def test_make_image_builds_what_the_component_declares(component):
    """What CI runs, without Docker: `build-images.sh` fails on the same mistake, minutes later."""
    command = ["make", "-n", "-C", str(ROOT / component.path), "image", "IMAGE_REGISTRY=", "IMAGE_TAG=names"]
    plan = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    assert set(re.findall(r"(?:-t|--tag)[ =](\S+):names\b", plan)) == set(component.images)
