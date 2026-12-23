"""`--maintenance` merges the change log in a bucket. Needs S3 only (see conftest.py), no Kafka."""

import datetime as dt
import json
from dataclasses import replace

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from cdc_applier.changelog import ChangeLogWriter
from cdc_applier.config import S3Config
from cdc_applier.events import EventParser, KafkaRecord

from conftest import CDC, run_applier

DAY = dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC)
FILES = 40
RECORDED = CDC / "applier/tests/unit/fixtures/postgres_messages.json"


def recorded_changes():
    """Messages of one topic from a real connector, a tombstone included."""
    messages = json.loads(RECORDED.read_text())
    for message in (m for m in messages if m["topic"].endswith(".customers")):
        key, value = (text.encode() if text else None for text in (message["key"], message["value"]))
        yield KafkaRecord(message["topic"], 0, 0, message["timestamp"], key, value)


class BucketLog:
    def __init__(self, endpoint, bucket, prefix):
        self.s3 = {"endpoint_url": endpoint, "region": "us-east-1", "allow_http": True}
        self.client = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1")
        self.bucket, self.prefix = bucket, prefix

    def write(self, files, day):
        writer = ChangeLogWriter(f"s3://{self.bucket}/{self.prefix}", S3Config(**self.s3))
        parser = EventParser("postgres")
        records = list(recorded_changes())
        for number in range(files):
            places = range(number * len(records), (number + 1) * len(records))
            events = [parser.parse(replace(r, offset=at)) for r, at in zip(records, places, strict=True)]
            writer.write(events, day + dt.timedelta(seconds=number))

    def page(self, **options):
        return self.client.list_objects_v2(Bucket=self.bucket, Prefix=f"{self.prefix}/", **options)

    def keys(self):
        return [entry["Key"] for entry in self.page()["Contents"]]

    def rows(self, keys):
        bodies = [self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read() for key in keys]
        table = pa.concat_tables(pq.ParquetFile(pa.BufferReader(body)).read() for body in bodies)
        return sorted(table.to_pylist(), key=lambda row: (row["_ingested_at"], row["_offset"]))

    def maintain(self):
        path = f"s3://{self.bucket}/{self.prefix}"
        table = {"name": "t", "topic": "cdc.t", "target": {"path": f"{path}-silver"}}
        job = {
            "version": 1,
            "source": {"connector": "postgres"},
            "kafka": {"bootstrap_servers": "unused:9092", "group_id": "g"},
            "tables": [{**table, "changelog": {"path": path}}],
            "s3": self.s3,
        }
        code, result, stderr = run_applier(job, "--maintenance")
        assert code == 0, stderr
        return result["tables"]["t"]["changelog"]


@pytest.fixture
def bucket_log(s3_endpoint, request):
    log = BucketLog(*s3_endpoint, request.node.name)
    log.write(FILES, DAY)
    return log


def test_a_closed_day_becomes_one_object(bucket_log):
    before = bucket_log.rows(bucket_log.keys())
    bucket_log.write(2, dt.datetime.now(dt.UTC) + dt.timedelta(days=1))  # not of today: it could be midnight
    open_day = set(bucket_log.keys()[FILES:])

    merged = bucket_log.maintain()

    assert merged == {"days": ["2026-12-20"], "files_added": 1, "files_removed": FILES, "rows": len(before)}
    (key,) = set(bucket_log.keys()) - open_day  # also no empty object with the name of the folder
    assert key.startswith(f"{bucket_log.prefix}/_ingest_date=2026-12-20/part-merged-")
    assert open_day < set(bucket_log.keys())
    assert bucket_log.rows([key]) == before
    assert bucket_log.maintain()["days"] == []


def test_a_listing_that_was_half_done_still_finds_every_event(bucket_log):
    """The merge deletes every small file after the first page of names: the next page has the merged one."""
    before = bucket_log.rows(bucket_log.keys())
    first = bucket_log.page(MaxKeys=FILES // 2)
    bucket_log.maintain()
    rest = bucket_log.page(StartAfter=first["Contents"][-1]["Key"])
    assert bucket_log.rows([entry["Key"] for entry in rest["Contents"]]) == before
