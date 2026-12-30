"""The numbers of analytics/metrics, for the page of their table: what each one means, and who answers for it.

`analytics/tools/check_metrics.py` checks the files. Here a file only has to be readable: one that is not is
named, and the other numbers stay. Asking for the value of one is in shared_numbers.py.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from portal_server.connections import Json
from portal_server.pipelines import Dataset, ReadError, read_yaml

METRICS = Path("analytics/metrics")
DIALECT = "trino"
WORDS = ("title", "description", "owner", "table", "unit", "rule")


def add_numbers(root: Path, tables: dict[str, Json]) -> list[str]:
    """Give each table its `numbers`. Returns what cannot be read.

    A file that cannot be read does not say its table. So every gold table of its domain gets `numbersUnread`:
    a number may be missing there.
    """
    problems = []
    for path in sorted((root / METRICS).glob("*/*.yaml")):
        name = path.relative_to(root).as_posix()
        try:
            table, number = _number(root, read_yaml(path, name), name)
            _known(table, tables, name)
            tables[table].setdefault("numbers", []).append({"name": path.stem, "file": name, **number})
        except ReadError as error:
            problems.append(str(error))
            for item in tables.values():
                if (item.get("path") or "").startswith(f"gold/{path.parent.name}/"):
                    item["numbersUnread"] = True
    return problems


def columns_in(formula: str) -> tuple[str, ...]:
    """The columns that a formula adds up."""
    used = [column.name for column in sqlglot.parse_one(formula, read=DIALECT).find_all(exp.Column)]
    return tuple(dict.fromkeys(used))


def _known(table: str, tables: dict[str, Json], name: str) -> None:
    if table not in tables:
        raise ReadError(f"{name}: no pipeline writes its table")


def _number(root: Path, content: Any, name: str) -> tuple[str, Json]:
    if not isinstance(content, dict):
        raise ReadError(f"{name}: this is not a number")
    if missing := [key for key in WORDS if not _is_text(content.get(key))]:
        raise ReadError(f"{name}: {', '.join(missing)} is missing, or is not a text")
    split_by = content.get("split_by")
    if not isinstance(split_by, list) or not all(isinstance(column, str) for column in split_by):
        raise ReadError(f"{name}: split_by is not a list of columns")
    parts = content["table"].split("/")
    if len(parts) != len(("layer", "domain", "table")):
        raise ReadError(f"{name}: table is not written as gold/<domain>/<table>")
    return Dataset(*parts).id, {
        "title": content["title"],
        "meaning": content["description"],
        "unit": content["unit"],
        "owner": content["owner"],
        "splitBy": split_by,
        "rule": _rule(root, content["rule"], name),
    }


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _rule(root: Path, link: str, name: str) -> Json:
    """The heading that the link names, and the paragraphs below it. Tables and examples stay in the file."""
    file, _, anchor = link.partition("#")
    path = root / file
    # The link comes from a file: it must not lead out of the documents.
    if Path(file).parent != Path("docs") or not path.is_file():
        raise ReadError(f"{name}: rule is not a link to a heading of a file in docs/")
    try:
        page = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReadError(f"{name}: {file} cannot be read ({type(error).__name__})") from None
    for section in re.split(r"^#{1,6} ", page, flags=re.M)[1:]:
        heading, _, text = section.partition("\n")
        if _anchor(heading) == anchor:
            blocks = [" ".join(block.split()) for block in text.strip().split("\n\n")]
            paragraphs = [_plain(block) for block in blocks if block and block[0] not in "|>-<!`#"]
            return {"title": _plain(heading), "text": paragraphs, "file": file}
    raise ReadError(f"{name}: {file} has no heading {anchor}")


def _anchor(heading: str) -> str:
    """As GitHub makes it, and as analytics/tools/check_metrics.py does."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"`|\*\*", "", text).strip()
