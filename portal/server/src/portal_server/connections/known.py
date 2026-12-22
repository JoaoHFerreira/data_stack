"""The connections of this portal. Not in the package itself: each module needs the shape that is there."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from portal_server.connections import (
    Connection,
    airflow,
    lake,
    lineage,
    metabase,
    prometheus,
    quality,
    sources,
    trino,
)

Connect = Callable[[Mapping[str, str], Path], Connection | None]
# The databases first: they know every column, and its place.
KNOWN: tuple[Connect, ...] = (
    sources.connect,
    airflow.connect,
    prometheus.connect,
    lineage.connect,
    lake.connect,
    quality.connect,
    metabase.connect,
    trino.connect,
)


def connections(settings: Mapping[str, str], repository: Path) -> list[Connection]:
    return [found for connect in KNOWN if (found := connect(settings, repository))]
