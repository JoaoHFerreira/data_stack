"""Which table fills a topic: the Debezium connectors of ``cdc/connectors/``.

A topic names its table (``<topic.prefix>.<schema>.<table>``) but not the server or, for PostgreSQL,
the database: only the connector does. As in the job specs, a property that this file does not know
could rename, mask or reroute something, so the tables of such a connector are unknown.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.specs import DEFAULT_PORTS, TopicSource, table_dataset

_CLASSES = {
    "io.debezium.connector.postgresql.PostgresConnector": "postgres",
    "io.debezium.connector.mysql.MySqlConnector": "mysql",
}
# None changes which table a topic holds, or the name or the value of a column.
_CAPTURE = (
    *("connector.class", "tasks.max", "topic.prefix", "table.include.list", "database.include.list"),
    "column.exclude.list",
    *("plugin.name", "slot.name", "slot.drop.on.stop", "publication.name", "publication.autocreate.mode"),
    *("snapshot.mode", "snapshot.fetch.size", "snapshot.locking.mode", "incremental.snapshot.chunk.size"),
    *("signal.enabled.channels", "signal.data.collection", "include.schema.changes"),
    *("tombstones.on.delete", "skipped.operations", "provide.transaction.metadata"),
    *("event.deserialization.failure.handling.mode", "inconsistent.schema.handling.mode"),
)
_CONNECTION = (
    *("database.hostname", "database.port", "database.dbname", "database.user", "database.password"),
    *("database.sslmode", "database.ssl.mode", "database.server.id", "connect.keep.alive"),
    *("heartbeat.interval.ms", "heartbeat.action.query", "poll.interval.ms", "max.batch.size"),
    "max.queue.size",
)
# How a type travels; the applier turns it back into the type of the table.
_FORMAT = (
    *("decimal.handling.mode", "time.precision.mode", "interval.handling.mode", "hstore.handling.mode"),
    *("binary.handling.mode", "bigint.unsigned.handling.mode"),
    *("key.converter", "key.converter.schemas.enable"),
    *("value.converter", "value.converter.schemas.enable"),
)
KNOWN_PROPERTIES = frozenset([*_CAPTURE, *_CONNECTION, *_FORMAT])
_KNOWN_PREFIXES = ("schema.history.internal.", "topic.creation.")
# The modes whose first run copies the rows that are already in the table, and then follows it.
_WHOLE_TABLE = ("initial", "always", "when_needed")
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Z][A-Z0-9_]*)\s*\}\}")
_COLUMN = re.compile(r"\w+\.\w+\.\w+")
_OVERRIDE = "config."
_MAX_REFERENCES = 10


@dataclass(frozen=True)
class Connector:
    name: str
    config: tuple[tuple[str, str], ...]

    @classmethod
    def parse(cls, raw: Any) -> Connector:
        config = raw.get("config") if isinstance(raw, Mapping) else None
        if not isinstance(config, Mapping):
            raise LineageError("this is not a connector: it needs `name` and `config`")
        return cls(str(raw.get("name")), tuple(sorted((str(k), str(v)) for k, v in config.items())))

    def fills(self, topic: str) -> bool:
        return topic.startswith(f"{dict(self.config).get('topic.prefix')}.")

    def source_of(self, kind: str, topic: str) -> TopicSource:
        """Raises :class:`UnresolvedError` when the table is not proven."""
        self._refuse_what_is_not_known(kind)
        name = topic.removeprefix(f"{self._text('topic.prefix')}.")
        listed = [entry.strip().replace("\\.", ".") for entry in self._text("table.include.list").split(",")]
        # An entry may be a regular expression, and Debezium replaces some letters of a table in the
        # topic's name: only a table that is listed by its own name is certain.
        if name not in listed or name.count(".") != 1:
            raise UnresolvedError(
                f"connector {self.name} does not list the table of topic {topic} by its name"
            )
        schema, table = name.split(".")
        server = f"{self._text('database.hostname')}:{self._text('database.port', str(DEFAULT_PORTS[kind]))}"
        database = self._text("database.dbname") if kind == "postgres" else schema
        return TopicSource(
            table_dataset(kind, server, database, schema, table),
            missing_rows=self._missing_rows(),
            left_out=self._left_out(name),
        )

    def _refuse_what_is_not_known(self, kind: str) -> None:
        config = dict(self.config)
        if _CLASSES.get(config.get("connector.class", "")) != kind:
            raise UnresolvedError(f"connector {self.name} is not a Debezium connector for {kind}")
        unknown = [
            name for name in config if name not in KNOWN_PROPERTIES and not name.startswith(_KNOWN_PREFIXES)
        ]
        if unknown:
            raise UnresolvedError(
                f"connector {self.name} sets {unknown[0]}, which may change a table or its columns"
            )

    def _text(self, name: str, default: str = "") -> str:
        value = dict(self.config).get(name) or default
        if not value or "${" in value or "{{" in value:
            raise UnresolvedError(f"connector {self.name} does not tell its {name}")
        return value

    def _left_out(self, table: str) -> tuple[str, ...]:
        """An entry may be a regular expression: only a column that is listed by its own name is certain."""
        listed = dict(self.config).get("column.exclude.list", "").replace("\\.", ".").split(",")
        names = [entry.strip() for entry in listed if entry.strip()]
        if unclear := [name for name in names if not _COLUMN.fullmatch(name)]:
            raise UnresolvedError(f"connector {self.name} leaves out {unclear[0]}, which is not one column")
        return tuple(name.rpartition(".")[2] for name in names if name.rpartition(".")[0] == table)

    def _missing_rows(self) -> tuple[str, ...]:
        config = dict(self.config)
        reasons = []
        mode = config.get("snapshot.mode", "initial")
        if mode not in _WHOLE_TABLE:
            reasons.append(f"snapshot.mode {mode}: the topic may not hold every row of the table")
        skipped = config.get("skipped.operations", "t")
        if skipped not in ("t", "none"):
            reasons.append(f"skipped.operations {skipped}: some changes are left out")
        return tuple(reasons)


class TopicTables:
    """The table behind each topic, by the connectors that are known."""

    def __init__(self, connectors: Iterable[Connector] = ()):
        self._connectors = tuple(dict.fromkeys(connectors))

    def __call__(self, kind: str, topic: str) -> TopicSource:
        writers = [connector for connector in self._connectors if connector.fills(topic)]
        if len(writers) != 1:
            which = (
                "more than one of the given connectors fills it" if writers else "its connector is not given"
            )
            return TopicSource(unknown=f"it comes from the Kafka topic {topic}, and {which}")
        try:
            return writers[0].source_of(kind, topic)
        except UnresolvedError as reason:
            return TopicSource(unknown=str(reason))


def read_connectors(path: Path) -> list[Connector]:
    """An instance file of ``cdc/connectors``, the values of the kafka chart, or rendered JSON.

    JSON is what ``cdcctl render`` prints: one connector, or a list of them.
    """
    if path.suffix == ".env":
        return [_InstanceRenderer(path.resolve().parents[2]).render(path)]
    content = _load(path)
    if isinstance(content, Mapping) and isinstance(content.get("connectors"), Mapping):
        folder = path.resolve().parent / "files" / "connectors"
        renderer = _InstanceRenderer(folder)
        items = content["connectors"].get("items") or []
        if not all(isinstance(item, Mapping) and "instance" in item for item in items):
            raise LineageError(f"{path} has a connector without `instance`")
        return [
            renderer.render(folder / "instances" / item["instance"], item.get("vars"), item.get("config"))
            for item in items
        ]
    return [Connector.parse(item) for item in (content if isinstance(content, list) else [content])]


def _load(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise LineageError(f"cannot read {path}: {exc}") from None


class _InstanceRenderer:
    """What ``cdcctl render`` does. A variable without a value stays, and is refused where it is used."""

    def __init__(self, folder: Path):
        self._templates = folder / "templates"

    def render(
        self,
        instance: Path,
        variables: Mapping[str, Any] | None = None,
        config: Mapping[str, Any] | None = None,
    ) -> Connector:
        given = _env_file(instance)
        template = given.pop("TEMPLATE", None)
        if template is None:
            raise LineageError(f"{instance} is not a connector instance: it has no TEMPLATE")
        values = _env_file(self._templates / f"{template}.defaults.env") | {
            name: value for name, value in given.items() if not name.startswith(_OVERRIDE)
        }
        values |= {name: str(value) for name, value in (variables or {}).items()}
        rendered = _load(self._templates / f"{template}.json")
        properties = dict(rendered["config"])
        properties |= {k.removeprefix(_OVERRIDE): v for k, v in given.items() if k.startswith(_OVERRIDE)}
        properties |= {name: str(value) for name, value in (config or {}).items()}
        filled = {name: _fill(value, values) for name, value in properties.items()}
        return Connector.parse({"name": _fill(rendered["name"], values), "config": filled})


def _fill(text: str, values: Mapping[str, str]) -> str:
    """A variable can name others. A cycle ends with a name left in the text."""
    for _ in range(_MAX_REFERENCES):
        filled = _PLACEHOLDER.sub(lambda match: values.get(match[1]) or match[0], text)
        if filled == text:
            break
        text = filled
    return text


def _env_file(path: Path) -> dict[str, str]:
    try:
        lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    except (OSError, UnicodeDecodeError) as exc:
        raise LineageError(f"cannot read {path}: {exc}") from None
    pairs = [line.partition("=") for line in lines if line and not line.startswith("#")]
    return {name.strip(): _unquoted(value.strip()) for name, _, value in pairs}


def _unquoted(value: str) -> str:
    quoted = len(value) > 1 and value[0] == value[-1] and value[0] in "'\""
    return value[1:-1] if quoted else value
