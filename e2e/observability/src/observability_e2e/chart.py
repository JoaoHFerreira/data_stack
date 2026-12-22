"""What the observability chart promises, read from its files."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CHART = Path(__file__).resolve().parents[4] / "k8s/charts/observability"


@dataclass(frozen=True)
class ChartExpectations:
    targets: frozenset[str]  # what Prometheus must read, as named by `target_name`
    dashboards: frozenset[str]  # uids

    @classmethod
    def load(cls) -> ChartExpectations:
        """With the default values: pipelines and CDC are both on."""
        cdc = yaml.safe_load((CHART / "values.yaml").read_text())["cdc"]
        appliers = {f"cdc-applier/{job}" for job in cdc["applierJobs"]}
        return cls(
            targets=frozenset({"airflow-exporter", "replication-slot-exporter", "kafka-connect"} | appliers),
            dashboards=frozenset(
                json.loads(file.read_text())["uid"] for file in (CHART / "files/dashboards").glob("*.json")
            ),
        )


def target_name(labels: dict[str, str]) -> str:
    """The job, and for an applier also which one."""
    return "/".join(labels[name] for name in ("job", "applier") if name in labels)


def rules_of(manifest: Path) -> list[dict[str, Any]]:
    """The alert rules of a rendered PrometheusRule."""
    groups = yaml.safe_load(manifest.read_text())["spec"]["groups"]
    return [rule for group in groups for rule in group["rules"]]
