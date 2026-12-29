"""Find the mistakes in the table descriptions of analytics/tables.

    check_tables.py [--json] [--tables FOLDER] [--pipelines FOLDER]

One line per mistake: the file, the column, what is wrong and the nearest right name. It reads every
file and says all mistakes at once. It needs no Docker and no network. It checks the form of a file,
never whether a meaning or a number is right: that is docs/business-rules.md.

What a type, a column name and a path look like is what jobs/register_tables.py accepts. The owners
are those of the pipelines (default_args.owner). Exit codes: 0 no mistake, 1 mistakes, 2 there is
nothing to check.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from difflib import get_close_matches
from pathlib import Path
from typing import Any

import yaml

from register_tables import COLUMN, PATH, TYPE, TYPE_NAMES

REPOSITORY = Path(__file__).resolve().parents[2]
TABLES = REPOSITORY / "analytics/tables"
PIPELINES = REPOSITORY / "airflow/dags/domains"
LAYERS = ("silver", "gold")
TABLE_KEYS = ("description", "owner", "keys", "columns")
COLUMN_KEYS = ("name", "type", "description")
PERSONAL = "personal"  # silver only: gold has no personal columns
LIVE = "live"  # silver only: kept up to date by CDC, so its files are Delta and not Parquet
LIVE_COLUMN = "_cdc_op"  # cdc-applier adds it to every table that it writes
# Names that other tools use, to say which of our types was meant. They are hints, not types.
OTHER_NAMES = {
    "string": "varchar",
    "str": "varchar",
    "text": "varchar",
    "char": "varchar",
    "int": "integer",
    "long": "bigint",
    "float": "double",
    "bool": "boolean",
    "datetime": "timestamp",
    "decimal": "decimal(p,s)",
    "numeric": "decimal(p,s)",
}
# A path in the comment at the top of a file.
NAMED_PATH = re.compile(r"\b((?:bronze|silver|gold)/\w+/\w+)")


@dataclass(frozen=True)
class Mistake:
    file: str
    column: str | None  # None: the mistake is not in one column
    message: str

    def __str__(self) -> str:
        column = f"column {self.column}: " if self.column else ""
        return f"{self.file}: {column}{self.message}"


Found = Iterator[tuple[str | None, str]]  # (column, message) of one file


def read_yaml(path: Path) -> tuple[str, Any]:
    """The text and the content of a YAML file. Raises ValueError with one line."""
    try:
        text = path.read_text(encoding="utf-8")
        return text, yaml.safe_load(text)
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark
        where = f", line {mark.line + 1}" if mark else ""
        raise ValueError(f"not valid YAML{where}: {error.problem}") from None
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as error:
        raise ValueError(f"cannot be read: {' '.join(str(error).split())}") from None


def meant(wrong: str, known: Iterable[str]) -> str:
    close = get_close_matches(wrong, list(known), n=1)
    return f", did you mean {close[0]}?" if close else ""


def is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def keys_of(content: dict[Any, Any], required: Sequence[str], optional: Sequence[str]) -> Iterator[str]:
    """Unknown and missing keys. A misspelled key is one mistake, not also a missing one."""
    known = (*required, *optional)
    misspelled = set()
    for key in content:
        if key in known:
            continue
        close = get_close_matches(str(key), [name for name in known if name not in content], n=1)
        misspelled.update(close)
        yield f'unknown key "{key}"' + (f", did you mean {close[0]}?" if close else "")
    for key in required:
        if key not in content and key not in misspelled:
            yield f"{key} is missing"


def _type_mistake(kind: Any) -> str | None:
    if isinstance(kind, str) and TYPE.fullmatch(kind):
        return None
    written = str(kind)
    plain = written.lower().replace(" ", "")
    names = {**{name: name for name in TYPE_NAMES}, **OTHER_NAMES}
    if TYPE.fullmatch(plain):
        hint = f", did you mean {plain}?"
    elif close := get_close_matches(plain, list(names), n=1):
        hint = f", did you mean {names[close[0]]}?"
    else:
        hint = f"; the types are {', '.join(TYPE_NAMES)}, decimal(p,s) and array(varchar)"
    return f'type "{written}" is not known{hint}'


def _column_mistakes(column: dict[Any, Any], layer: str) -> Iterator[str]:
    optional = () if layer == "gold" else (PERSONAL,)
    yield from keys_of(column, COLUMN_KEYS, optional)
    name = column.get("name")
    if "name" in column and not (isinstance(name, str) and COLUMN.fullmatch(name)):
        yield f'the name "{name}" must be lower case letters, digits and _, and not start with a digit'
    if "type" in column and (mistake := _type_mistake(column["type"])):
        yield mistake
    if "description" in column and not is_text(column["description"]):
        yield "description must say in words what the column means"
    if PERSONAL in optional and PERSONAL in column and not isinstance(column[PERSONAL], bool):
        yield f"{PERSONAL} must be true or false"


def _columns_mistakes(columns: Any, layer: str) -> Found:
    if not isinstance(columns, list) or not columns:
        yield None, "columns must be a list with at least one column"
        return
    seen: set[str] = set()
    for position, column in enumerate(columns, start=1):
        if not isinstance(column, dict):
            yield str(position), "must have name, type and description, each on its own line"
            continue
        name = column.get("name")
        label = name if is_text(name) else str(position)
        yield from ((str(label), message) for message in _column_mistakes(column, layer))
        if is_text(name):
            if name in seen:
                yield str(label), "is there twice"
            seen.add(str(name))


def _key_mistakes(keys: Any, columns: Any) -> Iterator[str]:
    if not isinstance(keys, list) or not keys or not all(is_text(key) for key in keys):
        yield "keys must be a list of column names, such as [order_id]"
        return
    for key in sorted({key for key in keys if keys.count(key) > 1}):
        yield f"key column {key} is named twice"
    if not isinstance(columns, list):
        return
    names = [column.get("name") for column in columns if isinstance(column, dict)]
    # A column without a readable name has its own line, and may be the key.
    if len(names) != len(columns) or not all(is_text(name) for name in names):
        return
    for key in dict.fromkeys(keys):
        if key not in names:
            yield f"key column {key} does not exist{meant(key, map(str, names))}"


def _place_mistakes(path: str, text: str) -> Iterator[str]:
    """``path`` is <layer>/<domain>/<table>: does it fit, and does the top comment say the same?"""
    parts = PATH.fullmatch(path)
    if not parts or parts["layer"] not in LAYERS:
        yield "a table file is silver/<domain>/<table>.yaml or gold/<domain>/<table>.yaml, in lower case"
        return
    top = []
    for line in text.splitlines():
        if not line.startswith("#"):
            break
        top.append(line)
    comment = "\n".join(top)
    named = NAMED_PATH.findall(comment)
    if other := next((name for name in named if name != path), None):
        yield f"the comment at the top says {other}, but the file is {path}"


def _live_mistakes(content: dict[Any, Any]) -> Iterator[str]:
    """A forgotten mark would open the table for SQL, so the columns have to say the same."""
    live = content.get(LIVE, False)
    if not isinstance(live, bool):
        yield f"{LIVE} must be true or false"
        return
    columns = content.get("columns")
    if not isinstance(columns, list):
        return
    names = [column.get("name") for column in columns if isinstance(column, dict)]
    if LIVE_COLUMN in names and not live:
        yield f"column {LIVE_COLUMN} is only in a table that CDC keeps up to date: add {LIVE}: true"
    if live and LIVE_COLUMN not in names:
        yield f"{LIVE}: true, but there is no column {LIVE_COLUMN}, which CDC adds to every table"


def _table_mistakes(path: str, text: str, content: Any, owners: set[str]) -> Found:
    yield from ((None, message) for message in _place_mistakes(path, text))
    if not isinstance(content, dict):
        yield None, f"the file must have the keys {', '.join(TABLE_KEYS)}"
        return
    layer = path.split("/", maxsplit=1)[0]
    optional = () if layer == "gold" else (LIVE,)
    yield from ((None, message) for message in keys_of(content, TABLE_KEYS, optional))
    if optional:
        yield from ((None, message) for message in _live_mistakes(content))
    if "description" in content and not is_text(content["description"]):
        yield None, "description must say in words what a row of the table is"
    owner = content.get("owner")
    if "owner" in content and not (isinstance(owner, str) and owner in owners):
        yield None, f'owner "{owner}" is not known{meant(str(owner), owners)}'
    if "columns" in content:
        yield from _columns_mistakes(content["columns"], layer)
    if "keys" in content:
        yield from ((None, message) for message in _key_mistakes(content["keys"], content.get("columns")))


def read_owners(pipelines: Path) -> tuple[set[str], list[Mistake]]:
    """Every default_args.owner of the pipelines and their _defaults.yaml."""
    owners: set[str] = set()
    mistakes = []
    for path in sorted(pipelines.glob("*/*.yaml")):
        try:
            content = read_yaml(path)[1]
        except ValueError as error:
            mistakes.append(Mistake(f"{path.parent.name}/{path.name} (pipeline)", None, str(error)))
            continue
        arguments = content.get("default_args") if isinstance(content, dict) else None
        if isinstance(arguments, dict) and is_text(arguments.get("owner")):
            owners.add(arguments["owner"])
    return owners, mistakes


def _is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def table_files(tables: Path) -> list[Path]:
    """Every file, also one that no program would read because of its name. Not the hidden ones."""
    return sorted(path for path in tables.rglob("*") if path.is_file() and not _is_hidden(path))


def _file_mistakes(tables: Path, file: Path, owners: set[str]) -> Found:
    if file.suffix != ".yaml":
        yield None, "no program reads this file: its name must end in .yaml"
        return
    try:
        text, content = read_yaml(file)
    except ValueError as error:
        yield None, str(error)
        return
    path = file.relative_to(tables).with_suffix("").as_posix()
    yield from _table_mistakes(path, text, content, owners)


def check(tables: Path, pipelines: Path) -> list[Mistake]:
    owners, mistakes = read_owners(pipelines)
    for file in table_files(tables):
        name = file.relative_to(tables).as_posix()
        mistakes += [Mistake(name, *found) for found in _file_mistakes(tables, file, owners)]
    return mistakes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check_tables.py", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--json", action="store_true", help="one JSON object instead of lines")
    parser.add_argument("--tables", type=Path, default=TABLES, help="default: analytics/tables")
    parser.add_argument("--pipelines", type=Path, default=PIPELINES, help="default: airflow/dags/domains")
    options = parser.parse_args(argv)
    files = len(table_files(options.tables))
    if not files:
        print(f"there are no table descriptions in {options.tables}", file=sys.stderr)
        return 2
    mistakes = check(options.tables, options.pipelines)
    if options.json:
        print(json.dumps({"version": 1, "files": files, "mistakes": [asdict(item) for item in mistakes]}))
    else:
        for mistake in mistakes:
            print(mistake)
        if not mistakes:
            print(f"{files} table descriptions: no mistake")
    return 1 if mistakes else 0


if __name__ == "__main__":
    sys.exit(main())
