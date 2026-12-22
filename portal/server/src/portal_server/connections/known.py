"""The connections of this portal. Not in the package itself: each module needs the shape that is there."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from portal_server.connections import Connection, lake, lineage, quality

Connect = Callable[[Mapping[str, str], Path], Connection | None]
KNOWN: tuple[Connect, ...] = (lake.connect, lineage.connect, quality.connect)


def connections(settings: Mapping[str, str], repository: Path) -> list[Connection]:
    return [found for connect in KNOWN if (found := connect(settings, repository))]
