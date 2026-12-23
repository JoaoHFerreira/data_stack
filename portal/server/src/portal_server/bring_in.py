"""A request to bring in a table becomes files: a pipeline (raw, then clean), and what the table means."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import yaml
from sqlglot import exp

from portal_server.connectors import FileChange, PipelineSpec, PipelineStep
from portal_server.pipelines import WayIn, way_in
from portal_server.requests import AskedColumn, AskedRule, BringIn, Json, Plan, Platform, RequestError
from portal_server.silver_types import NUMBERS, defined_type, silver_type
from portal_server.words import schedule_text, title_of

DEFINITIONS = "analytics/tables/silver"
ALLOWED_REJECTED = 0.01
"""As the other jobs: when more rows break a rule, the run stops and the table stays as it was."""
EMAIL = "^[^@ ]+@[^@ ]+[.][^@ ]+$"
MINUTES_TO_WORK = 60
SPREAD_DAILY = 30
"""Pipelines for one time start within half an hour, so that at least the other half is left."""
EARLY = 5
"""The hour of a weekly run, in UTC, on Monday."""
# What the engines add (processors/SILVER_JOB_SPEC.md, "Audit").
ADDED = (
    ("_ingested_at", "timestamp", "When the row was copied from the source"),
    ("_source", "varchar", "Where the row was copied from"),
    ("_silver_processed_at", "timestamp", "When this table was written"),
)
RESERVED = {*(name for name, _, _ in ADDED), "_record_hash", "_rejection_reason"}


@dataclass(frozen=True)
class KeptColumn:
    source: str
    """As the database calls it."""
    name: str
    """As the clean table calls it."""
    type: str
    """Of the silver spec."""
    meaning: str
    key: bool
    personal: bool

    def as_definition(self) -> Json:
        personal = {"personal": True} if self.personal else {}
        return {
            "name": self.name,
            "type": defined_type(self.type),
            "description": self.meaning,
            **personal,
        }


def plan(asked: BringIn, platform: Platform) -> Plan:
    platform.check_place(asked, ("bronze", "silver"))
    table = _source_table(asked, platform)
    way = way_in(platform.root, table["system"])
    if way is None:
        raise RequestError(
            f"No pipeline reads {table['system']} yet, so the portal does not know how a job reaches it. "
            "Ask the data team to connect it first."
        )
    return _Files(asked, platform, table, way).plan()


def _source_table(asked: BringIn, platform: Platform) -> Json:
    if any(table["id"] == asked.source for table in platform.tables):
        raise RequestError("This table is in the platform already.")
    found = next((table for table in platform.source_tables() if table["id"] == asked.source), None)
    if found is None:
        raise RequestError("No company system has this table now. Choose it again.")
    return found


class _Files:
    def __init__(self, asked: BringIn, platform: Platform, table: Json, way: WayIn) -> None:
        self._asked = asked
        self._platform = platform
        self._table = table
        self._way = way
        self._place = f"{asked.domain}/{asked.name}"
        self._columns = _kept_columns(asked.columns, table["columns"], way.source["type"])
        self._keys = self._key_columns()

    def plan(self) -> Plan:
        definition = FileChange(path=f"{DEFINITIONS}/{self._place}.yaml", content=self._definition())
        files = (*self._platform.writer.write(self._pipeline()), definition)
        for file in files:
            if (self._platform.root / file.path).exists():
                raise RequestError(f"There is a file {file.path} already. Choose another name.")
        return Plan(title=f"Bring in {self._table['name']}", body=self._body(), files=files)

    def _key_columns(self) -> list[str]:
        """The key of the database. Without one, a column that the person says is never twice the same."""
        keys = [column["name"] for column in self._table["columns"] if column.get("key")]
        kept = {column.source: column.name for column in self._columns}
        if lost := [name for name in keys if name not in kept]:
            raise RequestError(f"Keep {_names(lost)}: without it nobody can tell two rows apart.")
        keys = keys or [rule.column for rule in self._asked.rules if rule.kind == "unique"][:1]
        if not keys or keys[0] not in kept:
            raise RequestError(
                "The database has no key for this table. Choose a column that never has the same value twice."
            )
        return [kept[name] for name in keys]

    # ------------------------------------------------------------------ the jobs
    def _pipeline(self) -> PipelineSpec:
        asked, name = self._asked, self._asked.name
        raw = PipelineStep(
            name=f"bronze_{name}", image="duckdb-bronze", job=self._bronze(), secret=self._way.secret
        )
        clean = PipelineStep(
            name=f"silver_{name}", image="duckdb-silver", job=self._silver(), after=(raw.name,)
        )
        return PipelineSpec(
            domain=asked.domain,
            name=name,
            description=f"Bring in {self._table['name']} ({self._table['system']}), raw and then clean",
            owner=asked.owner,
            schedule=_schedule(asked),
            steps=(raw, clean),
        )

    def _bronze(self) -> Json:
        return {
            "version": 1,
            "source": {**self._way.source, "query": self._query()},
            "target": {"path": f"${{lake.bronze}}/{self._place}", "mode": "overwrite"},
            "run_log": self._run_log("bronze"),
        }

    def _query(self) -> str:
        """The columns by name: one that is left out, or that somebody adds later, never reaches the lake."""
        kind = self._way.source["type"]
        schema, _, name = self._table["name"].partition(".") if kind == "postgres" else ("", "", "")
        table = exp.table_(name or self._table["name"], db=schema or None, quoted=True)
        columns = [exp.column(column.source, quoted=True) for column in self._columns]
        return exp.select(*columns).from_(table).sql(dialect=kind)

    def _silver(self) -> Json:
        renamed = {column.source: column.name for column in self._columns if column.source != column.name}
        return {
            "version": 1,
            "source": {"path": f"${{lake.bronze}}/{self._place}"},
            "transform": {
                **({"rename": renamed} if renamed else {}),
                "trim": True,
                "empty_to_null": True,
                "cast": {column.name: column.type for column in self._columns},
            },
            "quality": {
                "on_cast_error": "quarantine",
                "rules": self._rules(),
                "max_rejected_ratio": ALLOWED_REJECTED,
                "quarantine": {"path": f"${{lake.quarantine}}/{self._place}", "mode": "overwrite"},
                "results": {"path": "${lake.quality}/silver", "run_id": "${run.id}"},
            },
            "target": {"path": f"${{lake.silver}}/{self._place}", "mode": "overwrite"},
            "run_log": self._run_log("silver"),
        }

    def _run_log(self, layer: str) -> Json:
        return {"path": f"${{lake.runs}}/{layer}/{self._place}/${{run.time}}"}

    def _rules(self) -> list[Json]:
        columns = {column.source: column for column in self._columns}
        rules = [_rule(rule, columns.get(rule.column)) for rule in self._asked.rules]
        return [rule for index, rule in enumerate(rules) if rule not in rules[:index]]

    # ------------------------------------------------------------------ the words
    def _definition(self) -> str:
        added = [{"name": name, "type": kind, "description": meaning} for name, kind, meaning in ADDED]
        content = {
            "description": _one_line(self._asked.meaning),
            "owner": self._asked.owner,
            "keys": self._keys,
            "columns": [*(column.as_definition() for column in self._columns), *added],
        }
        text = yaml.safe_dump(content, sort_keys=False, allow_unicode=True, width=10_000)
        return f"# Files in silver/{self._place}. Format: analytics/README.md.\n{text}"

    def _sounds_personal(self) -> list[str]:
        sounds = {column["name"] for column in self._table["columns"] if column.get("soundsPersonal")}
        return [column.source for column in self._columns if column.source in sounds]

    def _body(self) -> str:
        asked, table = self._asked, self._table
        personal = [column.source for column in self._columns if column.personal]
        doubted = [name for name in self._sounds_personal() if name not in personal]
        left_out = [column.name for column in asked.columns if column.keep == "leave out"]
        rules = [f"  - {_rule_in_words(rule)}" for rule in asked.rules] or ["  - none"]
        lines = [
            "## What",
            "",
            f"Brings in `{table['name']}` ({table['system']}): a raw copy in `bronze/{self._place}`, and a "
            f"clean table in `silver/{self._place}`.",
            "",
            "## Why",
            "",
            f"Somebody asked for it in the data portal. One row is: {_one_line(asked.meaning)}",
            "",
            "## Look at",
            "",
            f"- **Personal columns that stay readable:** {_names(personal) or 'none'}. Is each one needed?",
            f"- **Sound personal, and the request says that they are not:** {_names(doubted) or 'none'}.",
            f"- **Columns left out:** {_names(left_out) or 'none'}. They never reach the lake.",
            f"- **Owner:** {asked.owner}. They hear when it breaks.",
            f"- **When:** {schedule_text(_schedule(asked))}. Each run reads the whole table.",
            "- **Switch it on:** a new pipeline starts paused. After the merge, somebody turns it on once.",
            f"- **Rules:** a row that breaks one is set aside. When more than "
            f"{ALLOWED_REJECTED:.0%} of the rows do, the run stops and the table stays as it was:",
            *rules,
        ]
        return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ columns
def _kept_columns(asked: Sequence[AskedColumn], real: Sequence[Json], database: str) -> list[KeptColumn]:
    answers = {column.name: column for column in asked}
    names = [column["name"] for column in real]
    if len(answers) != len(asked):
        raise RequestError("A column is in the request twice.")
    if unknown := [name for name in answers if name not in names]:
        raise RequestError(f"The table has no column {_names(unknown)} now. Choose the table again.")
    if new := [name for name in names if name not in answers]:
        raise RequestError(f"Nobody looked at {_names(new)}. Say what happens with it.")
    kept = [
        _kept_column(column, answers[column["name"]], database)
        for column in real
        if answers[column["name"]].keep == "keep"
    ]
    if not kept:
        raise RequestError("Keep at least one column.")
    twice = [name for name, times in Counter(column.name for column in kept).items() if times > 1]
    if twice:
        same = [column.source for column in kept if column.name in twice]
        raise RequestError(f"{_names(same)} would have one name in the clean table. Leave one of them out.")
    return kept


def _kept_column(real: Json, answer: AskedColumn, database: str) -> KeptColumn:
    source = real["name"]
    kind = silver_type(database, real["stored"])
    if kind is None:
        raise RequestError(f"{_names([source])} holds binary data, which a table cannot show. Leave it out.")
    name = _clean_name(source)
    if not name or name in RESERVED:
        raise RequestError(f"{_names([source])} cannot be a name in a clean table. Leave it out.")
    meaning = _one_line(answer.meaning) or _one_line(real.get("meaning") or "")
    return KeptColumn(
        source=source,
        name=name,
        type=kind,
        meaning=meaning or f"{title_of(name)}, as the source has it",
        key=bool(real.get("key")),
        personal=answer.personal,
    )


def _clean_name(name: str) -> str:
    """Small letters, digits and `_`. Empty when it cannot start with a letter or `_`."""
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        return name
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    parts = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", plain)
    clean = re.sub(r"[^a-z0-9]+", "_", parts.lower()).strip("_")
    return clean if re.match(r"[a-z]", clean) else ""


# ------------------------------------------------------------------ rules
def _rule(asked: AskedRule, column: KeptColumn | None) -> dict[str, Any]:
    if column is None:
        raise RequestError(f"There is a rule about {_names([asked.column])}, which is left out.")
    fits = {
        "not-negative": column.type.startswith(NUMBERS),
        "email": column.type == "string",
    }
    if not fits.get(asked.kind, True):
        stored = defined_type(column.type)
        raise RequestError(f"The rule “{_rule_in_words(asked)}” does not fit: it is a {stored}.")
    rule: dict[str, dict[str, Any]] = {
        "unique": {"type": "unique", "columns": [column.name]},
        "filled": {"type": "not_null", "columns": [column.name]},
        "not-negative": {"type": "range", "column": column.name, "min": 0},
        "email": {"type": "regex", "column": column.name, "pattern": EMAIL},
    }
    return {**rule[asked.kind], "action": "quarantine"}


def _rule_in_words(rule: AskedRule) -> str:
    says = {
        "unique": "never has the same value twice",
        "filled": "is never empty",
        "not-negative": "is never below zero",
        "email": "is an e-mail address",
    }
    return f"{_names([rule.column])} {says[rule.kind]}"


# ------------------------------------------------------------------ time
def _schedule(asked: BringIn) -> str:
    """Not all at one minute: each pipeline has its own, and keeps it."""
    spread = _spread(f"{asked.domain}/{asked.name}")
    if asked.refresh == "Every hour":
        return f"{spread % 60} * * * *"
    if asked.refresh == "Every week":
        return f"{spread % 60} {EARLY} * * 1"
    if asked.ready_by is None:
        raise RequestError("Say when it must be ready.")
    before = timedelta(minutes=MINUTES_TO_WORK - spread % SPREAD_DAILY)
    start = datetime.strptime(asked.ready_by, "%H:%M") - before
    return f"{start.minute} {start.hour} * * *"


def _spread(name: str) -> int:
    return hashlib.sha256(name.encode()).digest()[0]


# ------------------------------------------------------------------ text
def _one_line(text: str) -> str:
    return " ".join(text.split())


def _names(names: Sequence[str]) -> str:
    return ", ".join(f"`{_one_line(name)}`" for name in names)
