"""Writes the gold tables of the commerce pipeline to a lake, from a few sales made up here.

Runs in the environment of processors/duckdb/gold, with its processor and its hand-made silver rows:
write_gold.py <folder for the silver files> <jobs of the pipeline, as JSON>
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from gold_duckdb.cli import main
from pyarrow.fs import S3FileSystem
from tests.commerce import SCHEMAS, Shop

CUBE, BALL = 7, 8


def sales() -> Shop:
    shop = Shop()
    amounts = {"discount_total": "10.00", "shipping_total": "12.00", "tax_total": "8.00"}
    shop.order(1, "2026-05-10T12:00", (CUBE, 2, "50.00", "5.00"), (BALL, 1, "30.00", "0"), **amounts)
    shop.order(2, "2026-05-10T15:00", (BALL, 4, "30.00", "0"), channel="mobile")
    shop.order(3, "2026-05-11T09:00", (CUBE, 1, "50.00", "0"), status="cancelled")
    shop.order(4, "2026-06-01T09:00", (CUBE, 1, "50.00", "0"), status="refunded")
    shop.order(5, "2026-06-02T09:00", (CUBE, 1, "9.50", "0"), currency="USD", ship_to_country="US")
    # A name with a quote: it has to arrive as a value, and never as SQL.
    shop.order(6, "2026-06-02T10:00", (BALL, 1, "20.00", "0"), channel="partner's shop")
    shop.refund(4, "50.00", "2026-06-20T09:00")
    shop.shipment("2026-05-11T08:00", "2026-05-13T08:00", "2026-05-14")
    shop.shipment("2026-05-12T08:00", "2026-05-20T08:00", "2026-05-15")
    # Nothing of this carrier has arrived: its share on time is empty, not 0.
    shop.shipment("2026-06-02T08:00", None, "2026-06-05")
    shop.rows["shipments"][-1]["carrier"] = "new"
    return shop


def write_silver(folder: Path) -> None:
    for name, rows in sales().rows.items():
        (folder / name).mkdir(parents=True)
        pq.write_table(pa.Table.from_pylist(rows, SCHEMAS[name]), folder / name / "part-00000.parquet")


if __name__ == "__main__":
    write_silver(Path(sys.argv[1]))
    s3 = os.environ["AWS_ENDPOINT_URL_S3"]
    S3FileSystem(endpoint_override=s3, allow_bucket_creation=True).create_dir("lake")
    for job in json.loads(sys.argv[2]):
        if code := main(["--job-json", json.dumps(job)]):
            sys.exit(code)
