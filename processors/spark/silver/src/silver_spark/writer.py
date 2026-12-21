"""Silver file layout and commit rules (no Spark here, so they are unit-tested directly).

Spark writes a run's files into a hidden staging prefix (``_silver_tmp_<run id>/``, which
readers ignore). :func:`final_names` maps them to ``part-<5 digits>-<run uuid>.parquet``
under the same ``col=value/`` directories; the pipeline renames them, and only then
:func:`commit` deletes the files the mode replaces (safe overwrite). Append never touches
existing files.
"""

from __future__ import annotations

import logging
import posixpath
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from .errors import JobRuntimeError
from .spec import Location

if TYPE_CHECKING:
    from .storage import DataFile

log = logging.getLogger(__name__)

STAGING_PREFIX = "_silver_tmp_"


class Lake(Protocol):
    location: Location

    def exists(self) -> bool: ...
    def list_files(self) -> list[str]: ...
    def list_data_files(self) -> list[DataFile]: ...
    def delete(self, relatives: Sequence[str]) -> int: ...


@dataclass
class WriteResult:
    files: list[str] = field(default_factory=list)
    rows: int = 0
    directories: set[str] = field(default_factory=set)


def staging_dir(run_id: str) -> str:
    return f"{STAGING_PREFIX}{run_id}"


def _is_visible_parquet(relative: str) -> bool:
    return relative.endswith(".parquet") and not posixpath.basename(relative).startswith(("_", "."))


def final_names(staged: Sequence[str], run_id: str) -> list[tuple[str, str]]:
    """``(staged relative path, final relative path)`` for the Parquet files Spark wrote.

    ``staged`` is relative to the staging directory; partition directories are kept, file
    numbers run over the whole run in sorted order.
    """
    parquet = sorted(f for f in staged if _is_visible_parquet(f))
    out = []
    for index, relative in enumerate(parquet):
        directory = posixpath.dirname(relative)
        name = f"part-{index:05d}-{run_id}.parquet"
        out.append((relative, posixpath.join(directory, name) if directory else name))
    return out


def existing_files(storage: Lake) -> list[str]:
    return [f.relative for f in storage.list_data_files()] if storage.exists() else []


def doomed_files(mode: str, old_files: Sequence[str], written: WriteResult) -> list[str]:
    """The previous files a mode replaces."""
    if mode in ("overwrite", "merge"):
        return [f for f in old_files if f not in written.files]
    if mode == "overwrite_partitions":
        dirs = written.directories
        return [f for f in old_files if posixpath.dirname(f) in dirs and f not in written.files]
    return []


def commit(storage: Lake, mode: str, old_files: Sequence[str], written: WriteResult) -> int:
    """Delete what the mode replaces, after the new files are complete."""
    deleted = storage.delete(doomed_files(mode, old_files, written))
    if deleted:
        log.info("deleted %d previous file(s) from %s", deleted, storage.location.uri)
    return deleted


def check_error_if_exists(storage: Lake) -> None:
    if storage.exists() and storage.list_files():
        uri = storage.location.uri
        raise JobRuntimeError(f"target {uri} already holds files (mode error_if_exists)")
