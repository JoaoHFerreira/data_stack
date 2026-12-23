"""The monitoring tool: what is broken now, and how far the live tables are behind.

The names of the alerts are those of k8s/charts/observability. An alert is shown at a table only when its
labels name it: the pipeline that makes it, or the applier, table or connector of a live table.

"No alert" is not "all is well": what the tool has no rule or no data for is said to be unknown.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from portal_server import connectors
from portal_server.connections import Additions, Json
from portal_server.connectors import FiringAlert, Health, Measure
from portal_server.pipelines import APPLIER, CONNECTORS, ReadError, dataset, read_yaml

log = logging.getLogger("portal_server")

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
    "PipelineBehindTables": (
        "A pipeline did not use the newest data of the tables it reads. The tables it makes are old.",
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
PIPELINE_RULES = ("PipelineFailed", "PipelineLate", "PipelineBehindTables")
CDC_RULES = ("CdcApplierBehind", "CdcApplierDown", "CdcConnectorDown", "CdcConnectorBehind")
SLOT_RULES = ("ReplicationSlotGrowing",)
OF_RUNS: tuple[Measure, ...] = ("run_failed", "run_overdue_seconds")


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


@dataclass(frozen=True)
class Look:
    """One look at the tool, and its name for the sentences about it."""

    tool: str
    health: Health

    def value(self, measure: Measure, **labels: str) -> float | None:
        for reading in self.health.readings:
            if reading.measure == measure and labels.items() <= reading.labels.items():
                return reading.value
        return None

    def checks(self, *rules: str) -> bool:
        return self.health.working.issuperset(rules)


class Monitoring:
    kind = "monitoring"

    def __init__(self, tool: connectors.Monitoring, repository: Path) -> None:
        self.tool, self.title, self.repository = tool, tool.title, repository

    def routes(self) -> None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        look = Look(self.title, self.tool.look())
        made = {table["id"]: table["madeBy"] for table in tables if "madeBy" in table}
        live = [
            item
            for item in _live(self.repository)
            if made.get(item.table_id, {}).get("kind") == "change_stream"
        ]
        pipelines = {i: by["pipeline"] for i, by in made.items() if by["kind"] == "orchestrator"}
        runbook = _runbook(self.repository)
        alerts = [_alert(alert, runbook, _concerned(alert, pipelines, live)) for alert in look.health.alerts]
        watch = {i: _watch_pipeline(name, look) for i, name in pipelines.items()}
        watch.update({item.table_id: _watch_live(item, look) for item in live})
        dashboards = self.tool.dashboards
        monitoring = {
            "alerts": sorted(alerts, key=lambda a: (a["severity"] != "critical", a["since"], a["id"])),
            "unknown": _unknown(look, sorted(set(pipelines.values())), live),
            **({"dashboards": dashboards.model_dump()} if dashboards else {}),
        }
        return Additions({i: {"watch": value} for i, value in watch.items()}, {"monitoring": monitoring})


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


def _concerned(alert: FiringAlert, pipelines: Mapping[str, str], live: list[Live]) -> list[str]:
    """The tables that the labels of an alert name for certain. None: the alert is shown at Home only."""
    labels = alert.labels
    if alert.name in PIPELINE_RULES:
        return sorted(i for i, name in pipelines.items() if name == labels.get("pipeline"))
    if alert.name not in CDC_RULES:
        return []
    keys = [key for key in ("applier", "table", "connector", "server") if labels.get(key)]
    if not keys:
        return []
    return sorted(item.table_id for item in live if all(getattr(item, k) == labels[k] for k in keys))


# ------------------------------------------------------------------ what a table and the page get
def _alert(alert: FiringAlert, runbook: Mapping[str, list[str]], tables: list[str]) -> Json:
    means, todo = PLAIN.get(alert.name, (alert.summary or alert.name, "Tell the data team."))
    labels = [f"{name}={value}" for name, value in sorted(alert.labels.items()) if name != "severity"]
    return {
        "id": "/".join([alert.name, *labels]),
        **alert.model_dump(exclude={"labels"}),
        "means": means,
        "todo": todo,
        "steps": runbook.get(alert.name, []),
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


def _watch_pipeline(pipeline: str, look: Look) -> Json:
    unknown = []
    if not look.checks(*PIPELINE_RULES):
        unknown.append(f"{look.tool} has no working alert rules for pipelines.")
    elif any(look.value(measure, pipeline=pipeline) is None for measure in OF_RUNS):
        unknown.append(f"{look.tool} has no data about the runs of {pipeline}.")
    return {"unknown": unknown}


def _watch_live(item: Live, look: Look) -> Json:
    watch: Json = {"unknown": []}
    delay = look.value("change_delay_seconds", applier=item.applier, table=item.table)
    waiting = look.value("changes_waiting", applier=item.applier, table=item.table)
    if delay is None:
        watch["unknown"].append(f"{look.tool} has no data about the delay of this table.")
    else:
        watch["delaySeconds"] = round(delay)
    if waiting is not None:
        watch["waiting"] = round(waiting)
    if not look.checks(*CDC_RULES):
        watch["unknown"].append(f"{look.tool} has no working alert rules for live tables.")
    if look.value("reader_running", connector=item.connector) is None:
        watch["unknown"].append("Whether changes leave the source database is not known.")
    return watch


def _unknown(look: Look, pipelines: list[str], live: list[Live]) -> list[str]:
    """What the tool cannot tell now, so that no alert about it means nothing."""
    if not look.health.working & set(PLAIN):
        return [f"{look.tool} has none of the alert rules of the platform, so no alert means nothing."]
    found = []
    missing = [name for name in (*PIPELINE_RULES, *CDC_RULES, *SLOT_RULES) if not look.checks(name)]
    if missing:
        found.append(f"These alerts are not being checked: {', '.join(missing)}.")
    found += _no_data(
        "No data about the runs of",
        [p for p in pipelines if any(look.value(measure, pipeline=p) is None for measure in OF_RUNS)],
    )
    found += _no_data(
        "No delay is known for",
        [
            f"{item.applier}: {item.table}"
            for item in live
            if look.value("change_delay_seconds", applier=item.applier, table=item.table) is None
        ],
    )
    readers = sorted({item.connector or item.server for item in live})
    found += _no_data(
        "Not known whether these connectors run",
        [name for name in readers if look.value("reader_running", connector=name) is None],
    )
    if live and look.value("log_kept_bytes") is None:
        found.append("No data about the unread changes that the source database keeps.")
    return found


def _no_data(start: str, names: list[str]) -> list[str]:
    return [f"{start}: {', '.join(names)}."] if names else []
