"""What every lake storage implements. Paths are '/'-separated and relative to its location."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

import duckdb


class Storage(ABC):
    @abstractmethod
    def uri(self, rel: str = "") -> str:
        """Absolute path or URI (as DuckDB writes it) of ``rel`` under the target."""

    @abstractmethod
    def relative(self, uri: str) -> str:
        """Inverse of :meth:`uri`: a path returned by DuckDB -> path relative to the target."""

    @abstractmethod
    def list_files(self) -> list[str]:
        """Every file under the target (recursively, hidden ones included), sorted."""

    def prepare_dir(self, rel: str) -> None:  # noqa: B027 - optional hook
        """Make sure DuckDB can write files under ``rel`` (local: mkdir; S3: nothing)."""

    @abstractmethod
    def move_many(self, moves: Sequence[tuple[str, str]]) -> None:
        """Move files ``src -> dst`` inside the target (local: rename; S3: copy + delete)."""

    @abstractmethod
    def write_text(self, rel: str, text: str) -> None:
        """Write one small UTF-8 file, creating its directory when needed."""

    @abstractmethod
    def delete(self, rels: Sequence[str]) -> None:
        """Delete files (missing ones are ignored)."""

    @abstractmethod
    def remove_tree(self, rel: str) -> None:
        """Delete ``rel`` and everything under it (best effort, never raises)."""

    def configure_duckdb(self, con: duckdb.DuckDBPyConnection) -> None:  # noqa: B027 - optional hook
        """Give DuckDB what it needs to write here (S3: httpfs + a secret)."""
