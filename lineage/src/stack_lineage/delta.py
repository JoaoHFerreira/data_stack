"""What a Delta table is now and was before, from its transaction log.

The Parquet files of the folder are not enough: some belong to old versions of the table. Only the
log says what the table is now. The last ``metaData`` action holds the schema, in a commit or, when
the older commits were deleted, in a checkpoint
(https://github.com/delta-io/delta/blob/master/PROTOCOL.md).
"""

from __future__ import annotations

import datetime as dt
import json
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

import pyarrow as pa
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
_ARROW_TYPES = {
    "string": pa.string(),
    "long": pa.int64(),
    "integer": pa.int32(),
    "short": pa.int16(),
    "byte": pa.int8(),
    "double": pa.float64(),
    "float": pa.float32(),
    "boolean": pa.bool_(),
    "date": pa.date32(),
    "binary": pa.binary(),
    "timestamp": pa.timestamp("us", tz="UTC"),
    "timestamp_ntz": pa.timestamp("us"),
}
_DECIMAL = re.compile(r"^decimal\((\d+),\s*(\d+)\)$")
# Any other feature, such as deletion vectors, can hide rows of a file that the log lists.
_READABLE_FEATURES = {"timestampNtz"}
_CHECKPOINT_COLUMNS = ("txn", "protocol", "metaData", "add.path", "add.partitionValues")


@dataclass(frozen=True)
class DeltaFile:
    """``path`` is relative to the table, as on disk. Partition values are text, NULL as None."""

    path: str
    partitions: tuple[tuple[str, str | None], ...] = ()

    @classmethod
    def parse(cls, action: Mapping[str, Any]) -> DeltaFile:
        values = dict(action.get("partitionValues") or {})  # a checkpoint has a list of pairs
        return cls(unquote(action["path"]), tuple((name, value or None) for name, value in values.items()))


@dataclass(frozen=True)
class DeltaSnapshot:
    """One version of the table: ``transactions`` are the versions that its writers stored in it."""

    version: int
    types: Mapping[str, pa.DataType | None]  # None for a nested type
    partition_columns: tuple[str, ...]
    files: tuple[DeltaFile, ...]
    transactions: Mapping[str, int]


@dataclass(frozen=True)
class DeltaCommit:
    version: int
    info: Mapping[str, Any]
    removed: tuple[DeltaFile, ...]

    @property
    def operation(self) -> str:
        return str(self.info.get("operation") or "an operation without a name")

    @property
    def written_at(self) -> dt.datetime | None:
        millis = self.info.get("timestamp")
        return None if millis is None else dt.datetime.fromtimestamp(millis / 1000, dt.UTC)


class DeltaLog:
    """``root``: the folder of the table, as ``filesystem`` names it."""

    def __init__(self, filesystem: fs.FileSystem, root: str):
        self._filesystem = filesystem
        self._folder = posixpath.join(root, LOG_FOLDER)
        self._commits: dict[int, str] = {}
        self._written_millis: dict[int, int] = {}  # the times of the commit files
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

    def snapshot(self, version: int | None = None) -> DeltaSnapshot:
        """One version, the latest by default: the last checkpoint up to it, and every commit after that."""
        if version is None:
            version = max([*self._commits, *self._checkpoints])
        checkpoint = max((number for number in self._checkpoints if number <= version), default=None)
        state = _TableState()
        if checkpoint is not None:
            state.apply(self._checkpoint_actions(checkpoint))
        for number in range(0 if checkpoint is None else checkpoint + 1, version + 1):
            if number not in self._commits:
                raise LineageError(f"the Delta log {self._folder} has no version {number}")
            state.apply(self._commit_actions(number))
        try:
            return state.snapshot(version)
        except LineageError as exc:
            raise LineageError(f"{self._folder}: {exc}") from None

    def version_at(self, millis: int) -> int:
        """The version that delta-rs loads for a time: the last one whose commit file is not newer."""
        versions = sorted(self._commits)
        times = [self._written_millis[number] for number in versions]
        # delta-rs searches the files as if their times only grew, which a copy of the table need not keep.
        if times != sorted(times):
            raise LineageError("the times of the commit files are not in the order of the versions")
        older = [number for number, time in zip(versions, times, strict=True) if time <= millis]
        if older:
            return older[-1]
        if versions and versions[0] == 0:
            return 0  # delta-rs gives the first version for a time before it
        raise LineageError("the commit files of that time are deleted")

    def commits(self) -> Iterator[DeltaCommit]:
        """The newest first, as far back as the commits that are still there."""
        version = max(self._commits, default=-1)
        while version in self._commits:
            actions = self._commit_actions(version)
            infos = [action["commitInfo"] for action in actions if "commitInfo" in action]
            removed = tuple(DeltaFile.parse(action["remove"]) for action in actions if "remove" in action)
            yield DeltaCommit(version, infos[0] if infos else {}, removed)
            version -= 1

    def _commit_actions(self, version: int) -> list[dict[str, Any]]:
        text = self._read(self._commits[version]).decode()
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def _checkpoint_actions(self, version: int) -> Iterator[dict[str, Any]]:
        for name in self._checkpoints[version]:
            with self._open(name) as handle:
                table = pq.ParquetFile(handle).read(columns=list(_CHECKPOINT_COLUMNS))
            for row in table.to_pylist():
                yield {kind: action for kind, action in row.items() if action is not None}

    def _list(self) -> None:
        selector = fs.FileSelector(self._folder, allow_not_found=True)
        try:
            found = [info for info in self._filesystem.get_file_info(selector) if info.is_file]
        except OSError as exc:
            raise LineageError(f"cannot list {self._folder}: {exc}") from None
        parts = defaultdict(list)
        for info in found:
            name = info.base_name
            if commit := _COMMIT.match(name):
                self._commits[int(commit[1])] = name
                self._written_millis[int(commit[1])] = info.mtime_ns // 1_000_000
            elif checkpoint := _CHECKPOINT.match(name):
                parts[int(checkpoint[1]), int(checkpoint["parts"] or 1)].append(name)
        # A checkpoint in several files counts only when all of them are there.
        self._checkpoints = {
            version: found for (version, total), found in parts.items() if len(found) == total
        }

    def _schema_in_commit(self, version: int) -> str | None:
        if version not in self._commits:
            return None
        actions = self._commit_actions(version)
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


class _TableState:
    """The actions of the log, applied in order."""

    def __init__(self) -> None:
        self._files: dict[str, DeltaFile] = {}
        self._transactions: dict[str, int] = {}
        self._metadata: Mapping[str, Any] = {}
        self._protocol: Mapping[str, Any] = {}

    def apply(self, actions: Iterable[Mapping[str, Any]]) -> None:
        for action in actions:
            self._protocol = action.get("protocol") or self._protocol
            self._metadata = action.get("metaData") or self._metadata
            if "txn" in action:
                self._transactions[action["txn"]["appId"]] = action["txn"]["version"]
            if "remove" in action:
                self._files.pop(action["remove"]["path"], None)
            if "add" in action:
                self._files[action["add"]["path"]] = DeltaFile.parse(action["add"])

    def snapshot(self, version: int) -> DeltaSnapshot:
        self._refuse_what_is_not_known()
        fields = json.loads(self._metadata["schemaString"])["fields"]
        return DeltaSnapshot(
            version,
            {field["name"]: _arrow_type(field["type"]) for field in fields},
            tuple(self._metadata.get("partitionColumns") or ()),
            tuple(self._files.values()),
            self._transactions,
        )

    def _refuse_what_is_not_known(self) -> None:
        if not self._metadata.get("schemaString"):
            raise LineageError("the log has no schema that this tool can read")
        unknown = sorted(set(self._protocol.get("readerFeatures") or ()) - _READABLE_FEATURES)
        mapping = dict(self._metadata.get("configuration") or {}).get("delta.columnMapping.mode", "none")
        if mapping != "none":
            unknown.append("columnMapping")
        if unknown:
            raise LineageError(f"the table uses {', '.join(unknown)}, which this tool does not read")


def _arrow_type(kind: Any) -> pa.DataType | None:
    if not isinstance(kind, str):
        return None
    decimal = _DECIMAL.match(kind)
    return pa.decimal128(int(decimal[1]), int(decimal[2])) if decimal else _ARROW_TYPES.get(kind)


def _columns(schema: str) -> tuple[Column, ...]:
    return tuple(Column(field["name"], _type_name(field["type"])) for field in json.loads(schema)["fields"])


def _type_name(kind: Any) -> str:
    if isinstance(kind, str) and kind.startswith("decimal("):
        return kind.replace(" ", "")
    return _TYPE_NAMES.get(kind, "other") if isinstance(kind, str) else "other"
