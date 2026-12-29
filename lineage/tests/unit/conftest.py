"""A pipeline that leaves doubts, as the real one did until 2026-12-29."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

COMMERCE = Path(__file__).parents[3] / "airflow/dags/domains/commerce"
QUERY = re.compile(r'"query": "SELECT [^"]* FROM sales\.orders"')


@pytest.fixture
def whole_orders(tmp_path: Path) -> Path:
    """The real pipeline, but bronze copies `sales.orders` whole: then no job says which columns it has."""
    folder = shutil.copytree(COMMERCE, tmp_path / "dags/domains/commerce")
    pipeline = folder / "lake_daily.yaml"
    text, replaced = QUERY.subn('"table": "sales.orders"', pipeline.read_text(encoding="utf-8"))
    assert replaced == 1
    pipeline.write_text(text, encoding="utf-8")
    return pipeline
