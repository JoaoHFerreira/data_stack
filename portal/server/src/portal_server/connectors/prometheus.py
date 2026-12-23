"""Prometheus, a monitoring tool: which alerts fire, and what is measured. Only GET, only the query API.

PORTAL_PROMETHEUS_URL           address of Prometheus, such as http://localhost:9090. Without it,
                                not connected.
PORTAL_PROMETHEUS_GRAFANA_URL   address of Grafana as a person's browser reaches it: the page links to it.

The names of metrics and labels are those of k8s/charts/observability.
"""

from __future__ import annotations

import http.client
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from portal_server.connectors import AwayError, DashboardLink, FiringAlert, Health, Measure, Reading

Json = dict[str, Any]

log = logging.getLogger("portal_server")

TIMEOUT = 4.0
"""Seconds per request. A visit makes two, which stays below the time a page waits."""
LARGEST = 5_000_000
"""Bytes of one answer. The platform has a few hundred series at most."""
METRICS: dict[str, Measure] = {
    "airflow_dag_last_run_failed": "run_failed",
    "airflow_dag_overdue_seconds": "run_overdue_seconds",
    "cdc_applier_lag_seconds": "change_delay_seconds",
    "cdc_applier_lag_messages": "changes_waiting",
    "kafka_connect_connector_task_running": "reader_running",
    "postgres_replication_slot_retained_bytes": "log_kept_bytes",
}
LABELS = {"dag_id": "pipeline"}
"""The others have the name that the portal gives them."""


class Prometheus:
    title = "Prometheus"

    def __init__(self, url: str, grafana: str) -> None:
        self.url, grafana = url.rstrip("/"), grafana.rstrip("/")
        self.dashboards = DashboardLink(title="Grafana", link=grafana) if grafana else None

    def look(self) -> Health:
        groups = self._get("/api/v1/rules", type="alert")["groups"]
        rules = [rule for group in groups for rule in group["rules"]]
        series = self._get("/api/v1/query", query=f'{{__name__=~"{"|".join(METRICS)}"}}')["result"]
        firing = [
            _alert(rule["name"], alert)
            for rule in rules
            for alert in rule.get("alerts", [])
            if alert.get("state") == "firing"
        ]
        return Health(
            working=frozenset(rule["name"] for rule in rules if rule.get("health") == "ok"),
            alerts=tuple(firing),
            readings=tuple(_reading(item) for item in series if math.isfinite(float(item["value"][1]))),
        )

    def _get(self, path: str, **parameters: str) -> Any:
        address = f"{self.url}{path}?{urllib.parse.urlencode(parameters)}"
        try:
            with urllib.request.urlopen(address, timeout=TIMEOUT) as answer:  # noqa: S310
                content = json.loads(answer.read(LARGEST))
            if content["status"] != "success":
                raise AwayError("Prometheus answers with an error.")
            return content["data"]
        except urllib.error.HTTPError as error:
            raise AwayError(f"Prometheus answers with an error ({error.code}).") from None
        except (OSError, http.client.HTTPException):
            raise AwayError("Prometheus does not answer.") from None
        except (ValueError, KeyError, TypeError):
            raise AwayError("The answer of Prometheus cannot be read.") from None


def _labels(found: Mapping[str, str]) -> dict[str, str]:
    return {LABELS.get(name, name): value for name, value in found.items() if name != "__name__"}


def _reading(item: Json) -> Reading:
    metric = item["metric"]
    return Reading(measure=METRICS[metric["__name__"]], value=float(item["value"][1]), labels=_labels(metric))


def _alert(rule: str, alert: Json) -> FiringAlert:
    labels, annotations = alert["labels"], alert.get("annotations", {})
    link = annotations.get("runbook_url", "")
    return FiringAlert(
        name=rule,
        severity=labels.get("severity", "warning"),
        since=alert.get("activeAt", ""),
        summary=annotations.get("summary", ""),
        runbook=link if link.startswith(("https://", "http://")) else "",
        labels=_labels(labels),
    )


def connect(settings: Mapping[str, str]) -> Prometheus | None:
    url = settings.get("PORTAL_PROMETHEUS_URL", "")
    if not url:
        return None
    grafana = settings.get("PORTAL_PROMETHEUS_GRAFANA_URL", "")
    # This address reaches the page: only a web address, and never one with a password in it.
    parts = urllib.parse.urlsplit(grafana)
    if grafana and (parts.scheme not in ("http", "https") or "@" in parts.netloc):
        log.warning("PORTAL_PROMETHEUS_GRAFANA_URL is left out: it needs http(s) and no user or password")
        grafana = ""
    return Prometheus(url, grafana)
