"""The dashboards of analytics/dashboards and the tables they read: from the files, without Metabase.

A card reads the names after FROM and JOIN in its `sql`, always as `<layer>_<domain>.<table>`
(analytics/README.md, "Which dashboards use a table"). Metabase is asked only for the link: see
connections/metabase.py.
"""

from __future__ import annotations

import re
from pathlib import Path

from portal_server.connections import Json
from portal_server.pipelines import Dataset, ReadError, read_yaml

DASHBOARDS = Path("analytics/dashboards")
READS = re.compile(r"(?i)\b(?:FROM|JOIN)\s+(\S+)")
TABLE = re.compile(r"(bronze|silver|gold)_(\w+)\.(\w+)")


def dashboard_files(root: Path) -> list[Path]:
    return sorted((root / DASHBOARDS).glob("*/*.yaml"))


def read_dashboards(root: Path) -> tuple[dict[str, list[Json]], list[str]]:
    """Table id -> the dashboards that read it, as `{"name": title}`; and the files that cannot be read."""
    by_table: dict[str, list[Json]] = {}
    problems: list[str] = []
    for path in dashboard_files(root):
        name = path.relative_to(root).as_posix()
        try:
            title, tables = _dashboard(read_yaml(path, name), name)
        except ReadError as error:
            problems.append(str(error))
            continue
        for table in tables:
            by_table.setdefault(table, []).append({"name": title})
    return by_table, problems


def _dashboard(content: Json, name: str) -> tuple[str, set[str]]:
    try:
        tables: set[str] = set()
        for card in content["cards"]:
            tables |= _tables(card["sql"], name)
        return str(content["name"]), tables
    except (KeyError, TypeError) as error:
        raise ReadError(f"{name}: the dashboard cannot be read ({type(error).__name__} {error})") from None


def _tables(sql: str, name: str) -> set[str]:
    found = set()
    for read in READS.findall(sql):
        word = read.rstrip(",;)")
        # `EXTRACT(year FROM day)` has no dot: it is not a table.
        if "." not in word:
            continue
        match = TABLE.fullmatch(word)
        if not match:
            raise ReadError(f"{name}: {word} is not written as <layer>_<domain>.<table>")
        found.add(Dataset(*match.groups()).id)
    return found
