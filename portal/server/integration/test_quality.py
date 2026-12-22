"""The quality results that duckdb-silver stored, read from MinIO with the key of the portal."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq

# The lake with the files of the engines: the same as for the lake itself.
from test_lake import ADMIN, filesystem, lake, portal, tables  # noqa: F401


def test_the_results_of_the_checks(portal):  # noqa: F811
    orders = tables(portal)["silver-shop-orders"]
    checks = {check["text"]: check.get("failed") for check in orders["checks"]}
    assert checks == {
        "order_id: never empty": 1,
        "status: one of new, paid": 1,
        "total: can be read as its type": 1,
    }
    run = orders["lastRun"]
    assert (run["rowsIn"], run["rejected"], run["stopped"]) == (4, 2, False)
    assert (orders["ranDays"], orders["badDays"]) == ([0], [0])
    assert tables(portal)["silver-live-items"]["noResults"]


def test_a_day_without_a_run_is_not_a_day_that_passed(portal, lake):  # noqa: F811
    fs = filesystem(lake, ADMIN)
    listed = fs.get_file_info(pafs.FileSelector("lake/quality/silver"))
    result = pq.read_table(listed[0].path, filesystem=fs, partitioning=None)
    clean = result.set_column(
        result.schema.get_field_index("violations"), "violations", pa.array([0] * result.num_rows, pa.int64())
    )
    when = datetime.now(UTC) - timedelta(days=3)
    clean = clean.set_column(
        clean.schema.get_field_index("started_at"),
        "started_at",
        pa.array([when] * result.num_rows, result.schema.field("started_at").type),
    )
    pq.write_table(clean, "lake/quality/silver/result-earlier.parquet", filesystem=fs)
    orders = tables(portal)["silver-shop-orders"]
    assert (orders["ranDays"], orders["badDays"]) == ([0, 3], [0])
    fs.delete_file("lake/quality/silver/result-earlier.parquet")
