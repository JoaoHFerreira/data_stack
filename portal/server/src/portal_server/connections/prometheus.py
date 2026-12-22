"""Prometheus: what is broken now, and how far the live tables are behind. Only GET, only the query API.

PORTAL_PROMETHEUS_URL           address of Prometheus, such as http://localhost:9090. Without it,
                                not connected.
PORTAL_PROMETHEUS_GRAFANA_URL   address of Grafana as a person's browser reaches it: the page links to it.

The names of alerts, metrics and labels are those of k8s/charts/observability. An alert is shown at a table
only when its labels name it: the pipeline that makes it, or the applier, table or connector of a live table.

"No alert" is not "all is well": what Prometheus has no rule or no data for is said to be unknown.
"""

from __future__ import annotations

import http.client
import json
import logging
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from portal_server.connections import Additions, AwayError, Json
from portal_server.pipelines import APPLIER, CONNECTORS, ReadError, dataset, read_yaml

log = logging.getLogger("portal_server")

TIMEOUT = 4.0
"""Seconds per request. A visit makes two, which stays below the time a page waits."""
LARGEST = 5_000_000
"""Bytes of one answer. The platform has a few hundred series at most."""
RUNBOOK = Path("k8s/charts/observability/RUNBOOK.md")

# What an alert means for the data, and what a person who uses the data can do. One per rule of the chart.
PLAIN = {
    "PipelineFailed": (
        "A pipeline failed. The tables it makes still have the data of its last good run.",
        "Numbers can be older than you expect. Ask the owner of the table before you use them.",
    ),
    "PipelineLate": (
        "A pipeline did not run or finish on time. Its tables may miss the newest data.",
        "Check how old the data is before you use it, or ask the owner of the table.",
    ),
    "PipelineDataMissing": (
        "Nobody can see whether the pipelines run. A failed or late pipeline would not show.",
        "Do not read the absence of pipeline alerts as good news. Tell the data team.",
    ),
    "CdcApplierBehind": (
        "Changes are waiting to reach a live table. Nothing is lost, but the table is old.",
        "Wait before you rely on the newest rows.",
    ),
    "CdcApplierDown": (
        "The program that writes live tables is not running. These tables stand still.",
        "Do not use these live tables for anything recent. Tell the data team.",
    ),
    "CdcConnectorDown": (
        "Changes no longer leave a source database. Its live tables stand still.",
        "Do not use these live tables for anything recent. Tell the data team.",
    ),
    "CdcConnectorBehind": (
        "Changes are read late from a source database. Its live tables are behind.",
        "Wait before you rely on the newest rows.",
    ),
    "ReplicationSlotGrowing": (
        "The source database keeps more and more unread changes. It can run out of disk and stop.",
        "Tell the data team today.",
    ),
    "ReplicationSlotDataMissing": (
        "Nobody can see how many unread changes the source database keeps.",
        "Tell the data team.",
    ),
}
PIPELINE_RULES = ("PipelineFailed", "PipelineLate")
CDC_RULES = ("CdcApplierBehind", "CdcApplierDown", "CdcConnectorDown", "CdcConnectorBehind")
SLOT_RULES = ("ReplicationSlotGrowing",)
METRICS = (
    "airflow_dag_last_run_failed",
    "airflow_dag_overdue_seconds",
    "cdc_applier_lag_seconds",
    "cdc_applier_lag_messages",
    "kafka_connect_connector_task_running",
    "postgres_replication_slot_retained_bytes",
)


@dataclass(frozen=True)
class Live:
    """A live table, by the labels that the exporters and the rules give it."""

    table_id: str
    applier: str
    table: str
    server: str
    """`cdc.<domain>.<source>`: the label `server` of Debezium."""
    connector: str
    """Empty when no file says for certain which connector reads it."""


@dataclass
class Data:
    """One look at the metrics: (metric, labels) -> value."""

    series: list[tuple[Mapping[str, str], float]] = field(default_factory=list)

    def value(self, name: str, **labels: str) -> float | None:
        for found, value in self.series:
            if found.get("__name__") == name and all(found.get(k) == v for k, v in labels.items()):
                return value
        return None


class Prometheus:
    name = "prometheus"

    def __init__(self, url: str, grafana: str, repository: Path) -> None:
        self.url, self.grafana, self.repository = url.rstrip("/"), grafana.rstrip("/"), repository

    def routes(self) -> APIRouter | None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        groups = self._get("/api/v1/rules", type="alert")["groups"]
        rules = [rule for group in groups for rule in group["rules"]]
        data = _data(self._get("/api/v1/query", query=f'{{__name__=~"{"|".join(METRICS)}"}}'))
        live = _live(self.repository)
        made = {table["id"]: table["madeBy"] for table in tables if "madeBy" in table}
        live = [item for item in live if made.get(item.table_id, {}).get("engine") == "cdc"]
        pipelines = {i: by["pipeline"] for i, by in made.items() if by["engine"] != "cdc"}
        working = {rule["name"] for rule in rules if rule.get("health") == "ok"}
        runbook = _runbook(self.repository)
        alerts = [
            _alert(rule["name"], alert, runbook, _concerned(rule["name"], alert["labels"], pipelines, live))
            for rule in rules
            for alert in rule.get("alerts", [])
            if alert.get("state") == "firing"
        ]
        watch = {i: _watch_pipeline(name, data, working) for i, name in pipelines.items()}
        watch.update({item.table_id: _watch_live(item, data, working) for item in live})
        monitoring = {
            "alerts": sorted(alerts, key=lambda a: (a["severity"] != "critical", a["since"], a["id"])),
            "unknown": _unknown(data, working, sorted(set(pipelines.values())), live),
            **({"grafana": self.grafana} if self.grafana else {}),
        }
        return Additions({i: {"watch": value} for i, value in watch.items()}, {"monitoring": monitoring})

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


def connect(settings: Mapping[str, str], repository: Path) -> Prometheus | None:
    url = settings.get("PORTAL_PROMETHEUS_URL", "")
    if not url:
        return None
    grafana = settings.get("PORTAL_PROMETHEUS_GRAFANA_URL", "")
    # This address reaches the page: only a web address, and never one with a password in it.
    parts = urllib.parse.urlsplit(grafana)
    if grafana and (parts.scheme not in ("http", "https") or "@" in parts.netloc):
        log.warning("PORTAL_PROMETHEUS_GRAFANA_URL is left out: it needs http(s) and no user or password")
        grafana = ""
    return Prometheus(url, grafana, repository)


def _data(result: Json) -> Data:
    data = Data()
    for item in result["result"]:
        value = float(item["value"][1])
        if math.isfinite(value):
            data.series.append((item["metric"], value))
    return data


# ------------------------------------------------------------------ which table is which
def _live(repository: Path) -> list[Live]:
    path = repository / APPLIER
    if not path.exists():
        return []
    connectors = _connector_names(repository)
    try:
        return [
            _live_table(applier, table, connectors)
            for applier, job in read_yaml(path, APPLIER.as_posix())["jobs"].items()
            for table in job["spec"]["tables"]
        ]
    except (ReadError, KeyError, TypeError, ValueError, AttributeError) as error:
        # The catalog of the files already says what is wrong with the file.
        log.warning("%s: %s", APPLIER, error)
        return []


def _live_table(applier: str, table: Json, connectors: Mapping[str, str]) -> Live:
    server = ".".join(table["topic"].split(".")[:3])
    target = dataset(table["target"]["path"]).id
    return Live(target, applier, table["name"], server, connectors.get(server, ""))


def _connector_names(repository: Path) -> dict[str, str]:
    """Topic prefix -> name of the connector, as cdc/connectors/templates/*.defaults.env makes them."""
    names = {}
    for path in sorted((repository / CONNECTORS).glob("*/*.env")):
        lines = (line.split("=", 1) for line in path.read_text().splitlines() if re.match(r"[A-Z_]+=", line))
        settings = {key: value.strip() for key, value in lines}
        if not {"DOMAIN", "SOURCE_NAME"} <= set(settings):
            continue
        source = f"{settings['DOMAIN']}.{settings['SOURCE_NAME']}"
        name = settings.get("CONNECTOR_NAME", f"cdc-{source.replace('.', '-')}").replace("_", "-")
        if "{" not in name:
            names[settings.get("TOPIC_PREFIX", f"cdc.{source}")] = name
    return names


def _concerned(rule: str, labels: Mapping[str, str], pipelines: Mapping[str, str], live: list[Live]) -> list:
    """The tables that the labels of an alert name for certain. None: the alert is shown at Home only."""
    if rule in PIPELINE_RULES:
        return sorted(i for i, name in pipelines.items() if name == labels.get("dag_id"))
    if rule not in CDC_RULES:
        return []
    keys = [key for key in ("applier", "table", "connector", "server") if labels.get(key)]
    if not keys:
        return []
    return sorted(item.table_id for item in live if all(getattr(item, k) == labels[k] for k in keys))


# ------------------------------------------------------------------ what a table and the page get
def _alert(rule: str, alert: Json, runbook: Mapping[str, list[str]], tables: list[str]) -> Json:
    labels, annotations = alert["labels"], alert.get("annotations", {})
    means, todo = PLAIN.get(rule, (annotations.get("summary", rule), "Tell the data team."))
    link = annotations.get("runbook_url", "")
    return {
        "id": "/".join([rule, *(f"{k}={v}" for k, v in sorted(labels.items()) if k != "severity")]),
        "name": rule,
        "severity": labels.get("severity", "warning"),
        "since": alert.get("activeAt", ""),
        "means": means,
        "todo": todo,
        "summary": annotations.get("summary", ""),
        "steps": runbook.get(rule, []),
        "runbook": link if link.startswith(("https://", "http://")) else "",
        "tables": tables,
    }


def _runbook(repository: Path) -> dict[str, list[str]]:
    """Alert name -> the numbered steps of its section, as plain text."""
    path = repository / RUNBOOK
    if not path.exists():
        return {}
    found = {}
    for section in re.split(r"^## ", path.read_text(), flags=re.M)[1:]:
        heading, _, text = section.partition("\n")
        steps = re.findall(r"^\d+\. (.*(?:\n {2,}.*)*)", text, flags=re.M)
        found[heading.strip()] = [_plain(step) for step in steps]
    return found


def _plain(markdown: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", markdown)
    return " ".join(re.sub(r"[`*]", "", text).split())


def _watch_pipeline(pipeline: str, data: Data, working: set[str]) -> Json:
    unknown = []
    if not set(PIPELINE_RULES) <= working:
        unknown.append("Prometheus has no working alert rules for pipelines.")
    elif any(data.value(metric, dag_id=pipeline) is None for metric in METRICS[:2]):
        unknown.append(f"Prometheus has no data about the runs of {pipeline}.")
    return {"unknown": unknown}


def _watch_live(item: Live, data: Data, working: set[str]) -> Json:
    watch: Json = {"unknown": []}
    delay = data.value("cdc_applier_lag_seconds", applier=item.applier, table=item.table)
    waiting = data.value("cdc_applier_lag_messages", applier=item.applier, table=item.table)
    if delay is None:
        watch["unknown"].append("Prometheus has no data about the delay of this table.")
    else:
        watch["delaySeconds"] = round(delay)
    if waiting is not None:
        watch["waiting"] = round(waiting)
    if not set(CDC_RULES) <= working:
        watch["unknown"].append("Prometheus has no working alert rules for live tables.")
    if data.value("kafka_connect_connector_task_running", connector=item.connector) is None:
        watch["unknown"].append("Whether changes leave the source database is not known.")
    return watch


def _unknown(data: Data, working: set[str], pipelines: list[str], live: list[Live]) -> list[str]:
    """What Prometheus cannot tell now, so that no alert about it means nothing."""
    if not working & set(PLAIN):
        return ["Prometheus has none of the alert rules of the platform, so no alert means nothing."]
    found = []
    missing = [name for name in (*PIPELINE_RULES, *CDC_RULES, *SLOT_RULES) if name not in working]
    if missing:
        found.append(f"These alerts are not being checked: {', '.join(missing)}.")
    found += _no_data(
        "No data about the runs of",
        [p for p in pipelines if any(data.value(metric, dag_id=p) is None for metric in METRICS[:2])],
    )
    found += _no_data(
        "No delay is known for",
        [
            f"{item.applier}: {item.table}"
            for item in live
            if data.value("cdc_applier_lag_seconds", applier=item.applier, table=item.table) is None
        ],
    )
    connectors = sorted({item.connector or item.server for item in live})
    found += _no_data(
        "Not known whether these connectors run",
        [c for c in connectors if data.value("kafka_connect_connector_task_running", connector=c) is None],
    )
    if live and data.value("postgres_replication_slot_retained_bytes") is None:
        found.append("No data about the unread changes that the source database keeps.")
    return found


def _no_data(start: str, names: list[str]) -> list[str]:
    return [f"{start}: {', '.join(names)}."] if names else []
