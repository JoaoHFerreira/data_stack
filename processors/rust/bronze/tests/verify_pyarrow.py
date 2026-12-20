"""Independent check of rust-bronze output with pyarrow (called by tests/integration.rs).

Usage: python -I verify_pyarrow.py <dataset dir> <case>
"""

import datetime as dt
import decimal
import sys

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

UTC_US = pa.timestamp("us", tz="UTC")


def load(path, partitioning=None):
    dataset = ds.dataset(path, format="parquet", partitioning=partitioning)
    return dataset.to_table()


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def rows_by_id(table):
    return {r["id"]: r for r in table.sort_by("id").to_pylist()}


def pg_all_types(path):
    t = load(path)
    s = t.schema
    expect = {
        "id": pa.int32(), "small": pa.int16(), "big": pa.int64(), "amount": pa.decimal128(12, 2),
        "wide": pa.decimal256(40, 5), "free": pa.string(), "r": pa.float32(), "d": pa.float64(),
        "flag": pa.bool_(), "born": pa.date32(), "seen": pa.timestamp("us"), "seen_tz": UTC_US,
        "at_time": pa.time64("us"), "raw": pa.binary(), "docb": pa.string(),
        "_ingested_at": UTC_US, "_source": pa.string(),
    }
    for name, typ in expect.items():
        check(s.field(name).type == typ, f"{name}: {s.field(name).type} != {typ}")
    r = rows_by_id(t)
    check(r[1]["amount"] == decimal.Decimal("1234.56"), r[1]["amount"])
    check(r[1]["wide"] == decimal.Decimal("12345678901234567890123456789012345.12345"), r[1]["wide"])
    check(r[1]["born"] == dt.date(2024, 2, 29), r[1]["born"])
    check(r[3]["born"] is None, "infinity -> null")
    check(r[1]["seen_tz"] == dt.datetime(2024, 1, 2, 1, 4, 5, tzinfo=dt.timezone.utc), r[1]["seen_tz"])
    check(r[1]["seen"] == dt.datetime(2024, 1, 2, 3, 4, 5, 123456), r[1]["seen"])
    check(r[1]["at_time"] == dt.time(12, 34, 56, 500000), r[1]["at_time"])
    check(r[1]["raw"] == b"\xde\xad\xbe\xef", r[1]["raw"])
    check(r[2]["amount"] is None and r[2]["name"] is None, "nulls")
    check(len({row["_ingested_at"] for row in r.values()}) == 1, "one _ingested_at per run")
    check(s.field("docb").metadata[b"source_type"] == b"jsonb", s.field("docb").metadata)


def pg_events(path):
    t = load(path)
    check(t.num_rows == 2500, t.num_rows)
    check(t.schema.field("id").type == pa.int32(), t.schema)
    check(sorted(t.column("id").to_pylist()) == list(range(1, 2501)), "ids")


def pg_events_partitioned(path):
    t = load(path, partitioning="hive")
    check(t.num_rows == 2500, t.num_rows)
    counts = {}
    for row in t.select(["day", "kind"]).to_pylist():
        key = (str(row["day"]), row["kind"])
        counts[key] = counts.get(key, 0) + 1
    check(len(counts) == 6, counts)
    check(sum(counts.values()) == 2500, counts)


def pg_empty(path):
    t = load(path)
    check(t.num_rows == 0, t.num_rows)
    check(t.schema.field("amount").type == pa.decimal128(5, 1), t.schema)
    check(t.schema.field("_ingested_at").type == UTC_US, t.schema)


def mysql_all_types(path):
    t = load(path)
    s = t.schema
    expect = {
        "flag": pa.bool_(), "tiny": pa.int8(), "usmall": pa.uint16(), "ubig": pa.uint64(),
        "amount": pa.decimal128(12, 2), "wide": pa.decimal256(65, 30), "born": pa.date32(),
        "seen": pa.timestamp("us"), "seen_ts": UTC_US, "yr": pa.int16(), "raw": pa.binary(),
        "doc": pa.string(), "at_time": pa.string(),
    }
    for name, typ in expect.items():
        check(s.field(name).type == typ, f"{name}: {s.field(name).type} != {typ}")
    r = rows_by_id(t)
    check(r[1]["ubig"] == 18446744073709551615, r[1]["ubig"])
    check(r[1]["amount"] == decimal.Decimal("1234.56"), r[1]["amount"])
    check(r[1]["seen"] == dt.datetime(2024, 1, 2, 3, 4, 5, 123456), r[1]["seen"])
    check(r[3]["born"] == dt.date(1000, 1, 1), r[3]["born"])
    check(r[1]["at_time"] == "-26:03:04.500", r[1]["at_time"])
    check(r[2]["amount"] is None, "nulls")
    meta = pq.ParquetFile(ds.dataset(path).files[0]).metadata.metadata
    check(b"bronze.run_id" in meta, meta)


CASES = {f.__name__: f for f in [pg_all_types, pg_events, pg_events_partitioned, pg_empty, mysql_all_types]}

if __name__ == "__main__":
    CASES[sys.argv[2]](sys.argv[1])
    print(f"pyarrow: {sys.argv[2]} OK")
