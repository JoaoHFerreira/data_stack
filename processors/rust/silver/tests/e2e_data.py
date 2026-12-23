"""The data of tests/e2e_docker.sh. `write` makes the bronze orders, locally and on S3; `check` compares
what the image wrote and printed with what SILVER_JOB_SPEC.md says it must be.

Usage: python -I e2e_data.py write|check <dir> <endpoint> <bucket> <prefix>
"""

import datetime as dt
import decimal
import hashlib
import json
import os
import sys

import boto3
import pyarrow as pa
import pyarrow.parquet as pq

mode, out, endpoint, bucket, prefix = sys.argv[1:]
s3 = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1")
INGESTED = dt.datetime(2026, 3, 10, 12, tzinfo=dt.UTC)

# NumPedido, Cliente, VlrTotal, DtPedido, Pago
ORDERS = [
    ("1", "Ana", "1.234,56", "01/03/2026 10:00:00", "N"),  # an older copy of order 1
    ("1", "  Ana  ", "1.300,00", "02/03/2026 09:00:00", "S"),
    ("2", "", "10,50", "02/03/2026 11:00:00", "N"),
    ("3", "N/A", "7,00", "02/03/2026 12:00:00", "S"),
    ("4", "Bia", "-5,00", "02/03/2026 13:00:00", "S"),  # below the range
    ("5", "Caio", "abc", "02/03/2026 14:00:00", "S"),  # not a number
    ("-", "Dani", "1,00", "02/03/2026 15:00:00", "S"),  # no order number
    ("6", "Eva", "0,00", "03/03/2026 08:30:00", "N"),
]


def utc(day, hour, minute=0):
    return dt.datetime(2026, 3, day, hour, minute, tzinfo=dt.UTC)


def money(text):
    return decimal.Decimal(text)


def write():
    names = ["NumPedido", "Cliente", "VlrTotal", "DtPedido", "Pago"]
    columns = {name: pa.array([row[i] for row in ORDERS], pa.string()) for i, name in enumerate(names)}
    columns["_ingested_at"] = pa.array([INGESTED] * len(ORDERS), pa.timestamp("us", tz="UTC"))
    path = f"{out}/lake/bronze/erp/orders/part-00000.parquet"
    os.makedirs(os.path.dirname(path))
    pq.write_table(pa.table(columns), path)
    s3.upload_file(path, bucket, f"{prefix}/bronze/part-00000.parquet")


def result(name):
    with open(f"{out}/{name}.json") as line:
        return json.load(line)


def expect(what, found, wanted):
    if found != wanted:
        sys.exit(f"e2e FAILED: {what}\n  found:  {found!r}\n  wanted: {wanted!r}")


def counts(line, *wanted_counts):
    """wanted_counts: rows_in, rows_deduplicated, rows_rejected, rows_quarantined, rows_out."""
    rows_in, deduplicated, rejected, quarantined, rows_out = wanted_counts
    keys = ["status", "engine", "rows_in", "rows_filtered", "rows_deduplicated", "rows_rejected"]
    keys += ["rows_quarantined", "rows_out"]
    wanted = ["ok", "rust", rows_in, 0, deduplicated, rejected, quarantined, rows_out]
    expect("counts of the result line", [line[k] for k in keys], wanted)


def violations(line):
    return {entry["rule"]: entry["violations"] for entry in line["quality"]}


# From files, not from io.BytesIO: a thread of pyarrow may let go of the Python object after Python has ended,
# and then the process aborts ("terminate called without an active exception") or never ends.
def read(folder, files):
    tables = [pq.read_table(f"{folder}/{name}", partitioning=None) for name in files]
    return pa.concat_tables(tables)


def record_hash(*texts):
    return hashlib.sha256("\x1f".join(texts).encode()).hexdigest()


def stamp(value):
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def check_local():
    line = result("local")
    counts(line, 8, 1, 3, 3, 4)
    wanted = {"cast_failed:order_id": 0, "cast_failed:amount": 1, "cast_failed:ordered_at": 0}
    wanted |= {"cast_failed:is_paid": 0, "not_null:order_id": 1, "not_null:ordered_at": 0}
    expect("violations", violations(line), wanted | {"range:amount": 1, "unique:order_id": 0})

    table = read(f"{out}/lake/silver/erp/orders", line["files"]).sort_by("order_id")
    types = {"order_id": pa.int64(), "customer": pa.string(), "amount": pa.decimal128(12, 2)}
    types |= {"ordered_at": pa.timestamp("us", tz="UTC"), "is_paid": pa.bool_()}
    types |= {"_ingested_at": pa.timestamp("us", tz="UTC")}
    types |= {"_silver_processed_at": pa.timestamp("us", tz="UTC"), "_record_hash": pa.string()}
    expect("columns and types", [(f.name, f.type) for f in table.schema], list(types.items()))
    orders = [
        (1, "Ana", money("1300.00"), utc(2, 9), True),
        (2, "unknown", money("10.50"), utc(2, 11), False),
        (3, "unknown", money("7.00"), utc(2, 12), True),
        (6, "Eva", money("0.00"), utc(3, 8, 30), False),
    ]
    business = ["order_id", "customer", "amount", "ordered_at", "is_paid"]
    expect("rows", [tuple(row[c] for c in business) for row in table.to_pylist()], orders)
    hashes = [record_hash(str(i), c, str(a), stamp(at), str(paid).lower()) for i, c, a, at, paid in orders]
    expect("_record_hash", table.column("_record_hash").to_pylist(), hashes)

    rejected = read(f"{out}/lake/quarantine/erp/orders", line["quarantine"]["files"]).to_pylist()
    columns = ["customer", "order_id", "amount", "_rejection_reason"]
    found = sorted(tuple(row[c] for c in columns) for row in rejected)
    wanted_rows = [
        ("Bia", 4, money("-5.00"), "range:amount"),
        ("Caio", 5, None, "cast_failed:amount"),
        ("Dani", None, money("1.00"), "not_null:order_id"),
    ]
    expect("quarantined rows", found, wanted_rows)


def keys_of(name):
    listed = s3.list_objects_v2(Bucket=bucket, Prefix=f"{prefix}/{name}/").get("Contents", [])
    return sorted(o["Key"].removeprefix(f"{prefix}/{name}/") for o in listed)


def check_s3():
    line = result("s3")
    # "-" is not a number: the cast fails and the row is dropped. Nothing deduplicates here.
    counts(line, 8, 0, 1, 0, 7)
    expect("files on S3", keys_of("silver"), sorted(line["files"]))
    expect("partitions", sorted({key.split("/")[0] for key in line["files"]}), ["Pago=N", "Pago=S"])
    found = {}
    for number, key in enumerate(line["files"]):
        s3.download_file(bucket, f"{prefix}/silver/{key}", f"{out}/s3-{number}.parquet")
        ids = read(out, [f"s3-{number}.parquet"]).column("order_id").to_pylist()
        found.setdefault(key.split("/")[0], []).extend(ids)
    found = {partition: sorted(ids) for partition, ids in found.items()}
    expect("order numbers by partition", found, {"Pago=N": [1, 2, 6], "Pago=S": [1, 3, 4, 5]})

    gated = result("gated")
    expect("status of the gated run", gated["status"], "failed")
    expect("files of the gated run", keys_of("gated"), [])


if mode == "write":
    write()
else:
    check_local()
    check_s3()
    print("e2e OK: rows, types, hashes and quarantine of the local lake; partitions on S3; the quality gate")
