"""Every test in this folder is an integration test (marker ``integration``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from spark_bronze_it import cli, lake, mysql, pg, s3  # noqa: F401 (fixtures)

HERE = Path(__file__).parent


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if HERE in Path(str(item.fspath)).parents:
            item.add_marker(pytest.mark.integration)
