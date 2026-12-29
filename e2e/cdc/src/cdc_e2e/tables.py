"""The tables CDC copies, read from the ConfigMap with the applier's jobs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

CDC = Path(__file__).resolve().parents[4] / "cdc"
EXCLUDED = "config.column.exclude.list="


@dataclass(frozen=True)
class CapturedTable:
    """A source table and its Delta table in silver."""

    connector: str  # postgres | mysql
    source: str  # <schema>.<table>, or <database>.<table> for MySQL
    silver_path: str
    soft_delete: bool
    left_out: frozenset[str] = frozenset()  # columns that the connector does not send


def left_out_columns() -> dict[str, frozenset[str]]:
    """By source table, what the connectors of the repository leave out: unused personal columns."""
    found: dict[str, frozenset[str]] = {}
    for instance in (CDC / "connectors/instances").rglob("*.env"):
        for line in instance.read_text().splitlines():
            for name in line.removeprefix(EXCLUDED).split(",") if line.startswith(EXCLUDED) else ():
                table, _, column = name.strip().rpartition(".")
                found[table] = found.get(table, frozenset()) | {column}
    return found


def load_captured_tables(config_map: Path) -> list[CapturedTable]:
    """Every table of every job (cdc/CDC_SPEC.md) of the ConfigMap, a file per job in its data."""
    tables, left_out = [], left_out_columns()
    for job_text in yaml.safe_load(config_map.read_text())["data"].values():
        job = yaml.safe_load(job_text)
        default_mode = job.get("apply", {}).get("delete_mode", "hard")
        tables += [
            CapturedTable(
                connector=job["source"]["connector"],
                # The topic is cdc.<domain>.<source>.<schema>.<table>.
                source=(source := ".".join(table["topic"].split(".")[-2:])),
                silver_path=table["target"]["path"],
                soft_delete=table.get("delete_mode", default_mode) == "soft",
                left_out=left_out.get(source, frozenset()),
            )
            for table in job["tables"]
        ]
    return tables
