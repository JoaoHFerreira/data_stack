"""The columns of a Delta table, from its transaction log.

The Parquet files of the folder are not enough: some belong to old versions of the table. Only the
log says what the table is now. The last ``metaData`` action holds the schema, in a commit or, when
the older commits were deleted, in a checkpoint
(https://github.com/delta-io/delta/blob/master/PROTOCOL.md).
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict
from typing import Any

import pyarrow.parquet as pq
from pyarrow import fs

from stack_lineage.errors import LineageError
from stack_lineage.model import Column

LOG_FOLDER = "_delta_log"
_COMMIT = re.compile(r"^(\d{20})\.json$")
_CHECKPOINT = re.compile(r"^(\d{20})\.checkpoint(\.\d{10}\.(?P<parts>\d{10}))?\.parquet$")
# The names of the job specs. A type that is not here is "other", as for Parquet files.
_TYPE_NAMES = {
    **{name: name for name in ("string", "double", "float", "boolean", "date", "binary", "timestamp")},
    "integer": "int",
    "long": "bigint",
    "short": "smallint",
    "byte": "tinyint",
    "timestamp_ntz": "timestamp",
}


class DeltaLog:
    """``root``: the folder of the table, as ``filesystem`` names it."""

    def __init__(self, filesystem: fs.FileSystem, root: str):
        self._filesystem = filesystem
        self._folder = posixpath.join(root, LOG_FOLDER)
        self._commits: dict[int, str] = {}
        self._checkpoints: dict[int, list[str]] = {}
        self._list()

    @property
    def exists(self) -> bool:
        return bool(self._commits or self._checkpoints)

    def columns(self) -> tuple[Column, ...]:
        """Walks back from the latest version to the one that last set the schema."""
        version = max([*self._commits, *self._checkpoints])
        while version in self._commits or version in self._checkpoints:
            schema = self._schema_in_commit(version) or self._schema_in_checkpoint(version)
            if schema is not None:
                return _columns(schema)
            version -= 1
        raise LineageError(f"the Delta log {self._folder} has no schema that this tool can read")

    def _list(self) -> None:
        selector = fs.FileSelector(self._folder, allow_not_found=True)
        try:
            names = [info.base_name for info in self._filesystem.get_file_info(selector) if info.is_file]
        except OSError as exc:
            raise LineageError(f"cannot list {self._folder}: {exc}") from None
        parts = defaultdict(list)
        for name in names:
            if commit := _COMMIT.match(name):
                self._commits[int(commit[1])] = name
            elif checkpoint := _CHECKPOINT.match(name):
                parts[int(checkpoint[1]), int(checkpoint["parts"] or 1)].append(name)
        # A checkpoint in several files counts only when all of them are there.
        self._checkpoints = {
            version: found for (version, total), found in parts.items() if len(found) == total
        }

    def _schema_in_commit(self, version: int) -> str | None:
        if version not in self._commits:
            return None
        text = self._read(self._commits[version]).decode()
        actions = [json.loads(line) for line in text.splitlines() if line.strip()]
        return next((action["metaData"]["schemaString"] for action in actions if "metaData" in action), None)

    def _schema_in_checkpoint(self, version: int) -> str | None:
        for name in self._checkpoints.get(version, []):
            with self._open(name) as handle:
                table = pq.ParquetFile(handle).read(columns=["metaData.schemaString"])
            rows = table["metaData"].to_pylist()
            found = [row["schemaString"] for row in rows if row and row["schemaString"]]
            if found:
                return str(found[0])
        return None

    def _read(self, name: str) -> bytes:
        with self._open(name) as handle:
            content: bytes = handle.read()
            return content

    def _open(self, name: str) -> Any:
        try:
            return self._filesystem.open_input_file(posixpath.join(self._folder, name))
        except OSError as exc:
            raise LineageError(f"cannot read {self._folder}/{name}: {exc}") from None


def _columns(schema: str) -> tuple[Column, ...]:
    return tuple(Column(field["name"], _type_name(field["type"])) for field in json.loads(schema)["fields"])


def _type_name(kind: Any) -> str:
    if isinstance(kind, str) and kind.startswith("decimal("):
        return kind.replace(" ", "")
    return _TYPE_NAMES.get(kind, "other") if isinstance(kind, str) else "other"
