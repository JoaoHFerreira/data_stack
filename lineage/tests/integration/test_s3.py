"""The lake on S3, with the settings of the ``lake-config`` ConfigMap (AWS variables)."""

from __future__ import annotations

from collections.abc import Iterator

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from moto.server import ThreadedMotoServer
from pyarrow import fs

from stack_lineage.lake import LakeDataset
from stack_lineage.model import Column
from stack_lineage.specs import lake_dataset


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = ThreadedMotoServer(port=0)
    server.start()
    host, port = server.get_host_and_port()
    settings = {
        "AWS_ENDPOINT_URL_S3": f"http://{host}:{port}",
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
        "AWS_REGION": "us-east-1",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    yield settings["AWS_ENDPOINT_URL_S3"]
    server.stop()


def test_reads_the_columns_of_a_bucket(endpoint: str) -> None:
    filesystem = fs.S3FileSystem(
        endpoint_override=endpoint.removeprefix("http://"), scheme="http", allow_bucket_creation=True
    )
    filesystem.create_dir("lake/bronze/t/day=1")
    pq.write_table(pa.table({"a": [1]}), "lake/bronze/t/day=1/part-0.parquet", filesystem=filesystem)
    dataset = LakeDataset(lake_dataset("s3://lake/bronze/t"))
    assert dataset.columns() == (Column("a", "bigint"), Column("day", "string"))
    ((_, table),) = dataset.tables()
    assert table.to_pylist() == [{"a": 1, "day": "1"}]
