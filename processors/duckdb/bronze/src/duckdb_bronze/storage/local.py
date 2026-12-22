"""Local disk (a path or a ``file://`` URI). Renames are atomic on one filesystem."""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import Path

from duckdb_bronze.config import LocalLocation
from duckdb_bronze.errors import JobRuntimeError
from duckdb_bronze.storage.base import Storage


class LocalStorage(Storage):
    def __init__(self, location: LocalLocation) -> None:
        self.root = location.path

    def uri(self, rel: str = "") -> str:
        return str(self.root / rel) if rel else str(self.root)

    def relative(self, uri: str) -> str:
        return Path(uri).relative_to(self.root).as_posix()

    def list_files(self) -> list[str]:
        if not self.root.exists():
            return []
        if not self.root.is_dir():
            raise JobRuntimeError(f"target path {self.root} exists and is not a directory")
        found = [
            (Path(directory) / name).relative_to(self.root).as_posix()
            for directory, _, names in os.walk(self.root)
            for name in names
        ]
        return sorted(found)

    def prepare_dir(self, rel: str) -> None:
        (self.root / rel).mkdir(parents=True, exist_ok=True)

    def move_many(self, moves: Sequence[tuple[str, str]]) -> None:
        for src, dst in moves:
            destination = self.root / dst
            destination.parent.mkdir(parents=True, exist_ok=True)
            (self.root / src).replace(destination)  # atomic rename on one filesystem

    def write_text(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def delete(self, rels: Sequence[str]) -> None:
        for rel in rels:
            (self.root / rel).unlink(missing_ok=True)
        self._prune_empty_directories()

    def remove_tree(self, rel: str) -> None:
        shutil.rmtree(self.root / rel, ignore_errors=True)

    def _prune_empty_directories(self) -> None:
        for directory, subdirs, names in os.walk(self.root, topdown=False):
            path = Path(directory)
            if path != self.root and not names and not any((path / d).exists() for d in subdirs):
                path.rmdir()
