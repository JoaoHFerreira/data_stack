"""What the pipeline under test needs, read from its YAML and from the CI registry."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
PIPELINE_FILE = ROOT / "airflow/dags/domains/commerce/lake_daily.yaml"
REGISTRY_FILE = ROOT / "ci/components.toml"


@dataclass(frozen=True)
class ImageSource:
    """An image and the component that builds it."""

    image: str
    component: str
    folder: str


def pipeline_tasks() -> list[dict[str, Any]]:
    tasks = yaml.safe_load(PIPELINE_FILE.read_text())["tasks"]
    return [task for task in tasks if task["operator"] == "kubernetes_pod"]


def written_tables(layer: str) -> set[str]:
    """What the pipeline under test writes: its tasks are named after the table, such as `silver_orders`."""
    prefix = f"{layer}_"
    names = (task["task_id"] for task in pipeline_tasks())
    return {name.removeprefix(prefix) for name in names if name.startswith(prefix)}


def registry_components() -> dict[str, dict[str, Any]]:
    return tomllib.loads(REGISTRY_FILE.read_text())["components"]


def required_images() -> list[ImageSource]:
    """The images of the pipeline's tasks, in task order and without repetitions."""
    images = dict.fromkeys(task["image"].split(":")[0] for task in pipeline_tasks())
    builders = {
        image: ImageSource(image, name, component["path"])
        for name, component in registry_components().items()
        for image in component.get("images", [])
    }
    return [builders[image] for image in images]
