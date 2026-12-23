"""The rows of a table that the CDC applier writes, now and in the versions that are still on disk."""

from __future__ import annotations

import datetime as dt
import itertools
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from stack_lineage.delta import DeltaCommit, DeltaFile, DeltaSnapshot
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.evidence import no_such_column
from stack_lineage.lake import LakeDataset, LakeFile
from stack_lineage.specs import (
    CDC_DELETED,
    CDC_METADATA,
    CDC_OP,
    CDC_POSITION,
    CDC_SOURCE_TS,
    PROCESSED_AT,
    SOURCE,
)

_APPLIER_MARK = "cdc_applier.table"  # sink.py puts it on every commit that it makes
_SAME_COLUMN = r't\.(?P<{0}>"(?:[^"]|"")+"|\w+) = s\.(?P={0})'
_MERGE_KEY = re.compile(rf"{_SAME_COLUMN.format('first')}(?: AND |$)")
_COMMITS_READ_FOR_THE_KEY = 100  # more than the applier writes between two checkpoints
# What sink.py of the applier reads to know how far a table is (CDC_SPEC.md, "Delivery guarantees").
_APPLIER_POSITIONS = "cdc_applier.positions"  # on every commit that moved the offsets
_APPLIER_HISTORY = 100
NOTHING_APPLIED = -1  # as an offset: the table knows the partition, but its rows have nothing of it


@dataclass(frozen=True)
class LiveRow:
    """The key of a row and what the applier wrote next to it; never another column."""

    file: LakeFile
    key: Mapping[str, Any]
    metadata: Mapping[str, Any]

    @property
    def op(self) -> str | None:
        return self.metadata.get(CDC_OP)

    @property
    def position(self) -> str | None:
        return self.metadata.get(CDC_POSITION) or None  # the applier writes '' for none

    @property
    def source_ts(self) -> dt.datetime | None:
        return self.metadata.get(CDC_SOURCE_TS)

    @property
    def written_at(self) -> dt.datetime | None:
        return self.metadata.get(PROCESSED_AT)

    @property
    def source(self) -> str | None:
        return self.metadata.get(SOURCE)

    @property
    def is_marked_deleted(self) -> bool:
        return bool(self.metadata.get(CDC_DELETED))


@dataclass(frozen=True)
class Removal:
    """The version that no longer has a row, and the row as it was just before."""

    commit: DeltaCommit
    row: LiveRow

    @property
    def is_by_applier(self) -> bool:
        return self.commit.operation == "MERGE" and _APPLIER_MARK in self.commit.info


@dataclass(frozen=True)
class LookBack:
    """``since``: the oldest version whose changes were read; ``stop``: why not further."""

    removal: Removal | None
    since: int
    stop: str = ""


class LiveTable:
    def __init__(self, dataset: LakeDataset):
        self._lake = dataset
        self.dataset = dataset.dataset
        self._log = dataset.delta_log
        if not self._log.exists:
            raise LineageError(f"{self.dataset} is not there: the applier has written nothing to it yet")
        self._now = self._log.snapshot()

    @property
    def version(self) -> int:
        return self._now.version

    @property
    def partition_columns(self) -> tuple[str, ...]:
        return self._now.partition_columns

    @cached_property
    def merge_columns(self) -> tuple[str, ...]:
        """What makes two rows the same row for the applier: the key, then the partition columns.

        The table does not say it, but the last merge does. Empty when no merge is left in the log.
        """
        commits = itertools.islice(self._log.commits(), _COMMITS_READ_FOR_THE_KEY)
        return next((found for found in map(_merged_by, commits) if found), ())

    def applied_offset(self, topic: str, partition: int) -> int | None:
        """The offset up to which the rows have the partition, as the applier reads it.

        None when the table knows nothing of it. Raises :class:`UnresolvedError` when it cannot be read.
        """
        transaction = f"kafka/{topic}/{partition}"
        offset = self._offsets.get(transaction)
        if offset is None and transaction in self._now.transactions:
            return NOTHING_APPLIED
        return offset

    @cached_property
    def _offsets(self) -> Mapping[str, int]:
        """A RESTORE brings old rows back and keeps the newest offsets: then the restored version tells."""
        for depth, commit in enumerate(self._log.commits()):
            if _APPLIER_POSITIONS in commit.info:
                break
            if commit.operation == "RESTORE":
                if depth >= _APPLIER_HISTORY:
                    raise UnresolvedError(
                        f"version {commit.version} restored an older one, and the applier does not look "
                        f"further back than {_APPLIER_HISTORY} versions"
                    )
                return self._offsets_of_restored(commit)
        return self._now.transactions

    def _offsets_of_restored(self, restore: DeltaCommit) -> Mapping[str, int]:
        """A restored version can itself come from a RESTORE: follow them to the rows."""
        while True:
            version, snapshot = self._restored_by(restore)
            earlier = (
                commit
                for commit in self._log.commits()
                if commit.version <= version
                and (_APPLIER_POSITIONS in commit.info or commit.operation == "RESTORE")
            )
            found = next(earlier, None)
            if found is None or _APPLIER_POSITIONS in found.info:
                return snapshot.transactions
            restore = found

    def _restored_by(self, restore: DeltaCommit) -> tuple[int, DeltaSnapshot]:
        """The version whose rows ``restore`` brought back; delta-rs notes it by number or by time."""
        parameters = restore.info.get("operationParameters") or {}
        try:
            version = parameters.get("version")
            if version is None:
                version = min(self._log.version_at(int(parameters["datetime"])), restore.version - 1)
            return int(version), self._log.snapshot(int(version))
        except (LineageError, KeyError, TypeError, ValueError) as exc:
            raise UnresolvedError(
                f"version {restore.version} restored an older one that cannot be read ({exc})"
            ) from None

    def typed(self, key: Mapping[str, str]) -> dict[str, Any]:
        """The values of the command line as the table holds them."""
        return {name: self._scalar(name, text).as_py() for name, text in key.items()}

    def rows_with(self, key: Mapping[str, Any]) -> list[LiveRow]:
        return list(self._rows(self._now.files, key))

    def look_back(self, key: Mapping[str, Any], versions: int) -> LookBack:
        """The last version that removed a row with this key. Only for a key that no row has now."""
        since = self._now.version + 1
        for commit in itertools.islice(self._log.commits(), versions):
            files = [file for file in commit.removed if self._may_hold(file, key)]
            if not self._lake.are_there([LakeFile(file.path) for file in files]):
                return LookBack(None, since, f"files that version {commit.version} replaced are deleted")
            since = commit.version
            row = next(self._rows(files, key), None)
            if row is not None:
                return LookBack(Removal(commit, row), since)
        if not since:
            return LookBack(None, since)
        read = self._now.version + 1 - since
        gone = "older versions are no longer in the log"
        return LookBack(None, since, "older ones were not read (--look-back)" if read == versions else gone)

    def _rows(self, files: Sequence[DeltaFile], key: Mapping[str, Any]) -> Iterator[LiveRow]:
        in_files = [name for name in key if name not in self.partition_columns]
        condition = pc.scalar(True)
        for name in in_files:
            # Without the cast, Arrow compares text with the string_view that delta-rs writes, and fails.
            value = pa.scalar(key[name], self._type(name))
            condition &= pc.field(name).cast(value.type) == value
        wanted = {LakeFile(file.path): file for file in files if self._may_hold(file, key)}
        for file, row in self._lake.rows(list(wanted), self._schema_with(in_files), condition):
            values = row | self._partition_values(wanted[file])
            metadata = {name: value for name, value in values.items() if name in CDC_METADATA}
            named = dict.fromkeys([*key, *self.merge_columns])
            yield LiveRow(file, {name: values[name] for name in named if name not in metadata}, metadata)

    def _schema_with(self, names: Sequence[str]) -> pa.Schema:
        """``names``, the key and the columns of the applier; partition columns are not in the files."""
        wanted = {*names, *self.merge_columns, *CDC_METADATA} - {*self.partition_columns}
        return pa.schema([(name, self._type(name)) for name in self._now.types if name in wanted])

    def _may_hold(self, file: DeltaFile, key: Mapping[str, Any]) -> bool:
        partitions = self._partition_values(file)
        return all(partitions[name] == key[name] for name in partitions if name in key)

    def _partition_values(self, file: DeltaFile) -> dict[str, Any]:
        values = dict(file.partitions) or LakeFile(file.path).partitions
        return {n: None if v is None else self._scalar(n, v).as_py() for n, v in values.items()}

    def _type(self, name: str) -> pa.DataType:
        if name not in self._now.types:
            raise no_such_column(name, list(self._now.types))
        kind = self._now.types[name]
        if kind is None:
            raise LineageError(f"{name} is a nested column, which cannot be searched")
        return kind

    def _scalar(self, name: str, text: str) -> pa.Scalar:
        kind = self._type(name)
        try:
            return pa.scalar(text, pa.string()).cast(kind)
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
            raise LineageError(f"{text!r} is not a value of {name}, which is {kind}") from None


def _merged_by(commit: DeltaCommit) -> tuple[str, ...]:
    """The columns of ``t.a = s.a AND t.b = s.b``; none for any other text."""
    if _APPLIER_MARK not in commit.info:
        return ()
    text = str(commit.info.get("operationParameters", {}).get("mergePredicate", ""))
    found = list(_MERGE_KEY.finditer(text))
    if "".join(match[0] for match in found) != text:
        return ()
    return tuple(_unquoted(match["first"]) for match in found)


def _unquoted(name: str) -> str:
    return name[1:-1].replace('""', '"') if name.startswith('"') else name
