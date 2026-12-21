"""Unit tests: pure Python, no database, no Docker, no network."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import pytest

from oltp_simulator.config import SeedConfig
from oltp_simulator.seed.dataset import DatasetGenerator

REFERENCE = datetime(2026, 12, 1, tzinfo=UTC)


def seed_config(**over: Any) -> SeedConfig:
    base: dict[str, Any] = dict(
        seed=42,
        scale=0.1,
        locales={"pt_BR": 0.65, "en_US": 0.35},
        reference_time=REFERENCE,
        history_days=365,
        messiness=0.05,
        batch_size=500,
        mysql_load_method="insert",
    )
    base.update(over)
    return SeedConfig(**base)


def generate(**over: Any) -> dict[str, list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for batch in DatasetGenerator(seed_config(**over)).batches():
        tables[batch.table].extend(batch.rows)
    return dict(tables)


@pytest.fixture(scope="session")
def dataset() -> dict[str, list[dict[str, Any]]]:
    return generate()
