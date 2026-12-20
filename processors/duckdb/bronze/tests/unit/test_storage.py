"""Storage helpers that need no service: local disk, and the DuckDB S3 secret."""

from __future__ import annotations

from pathlib import Path

import pytest

from duckdb_bronze import redact
from duckdb_bronze.config import LocalLocation, S3Config, S3Location
from duckdb_bronze.errors import JobRuntimeError
from duckdb_bronze.storage.local import LocalStorage
from duckdb_bronze.storage.s3 import S3Storage


def test_local_storage_lifecycle(tmp_path: Path) -> None:
    storage = LocalStorage(LocalLocation(tmp_path / "t"))
    assert storage.list_files() == []
    storage.prepare_dir("_staging-1/a=1")
    (tmp_path / "t" / "_staging-1" / "a=1" / "part-0.parquet").write_bytes(b"x")
    (tmp_path / "t" / ".hidden").write_bytes(b"x")
    assert storage.list_files() == [".hidden", "_staging-1/a=1/part-0.parquet"]
    assert (
        storage.relative(storage.uri("_staging-1/a=1/part-0.parquet"))
        == "_staging-1/a=1/part-0.parquet"
    )
    storage.move_many([("_staging-1/a=1/part-0.parquet", "a=1/part-00000-r.parquet")])
    storage.remove_tree("_staging-1")
    assert storage.list_files() == [".hidden", "a=1/part-00000-r.parquet"]
    storage.delete(["a=1/part-00000-r.parquet", "missing.parquet"])
    assert storage.list_files() == [".hidden"]
    assert not (tmp_path / "t" / "a=1").exists()  # empty directories are pruned


@pytest.fixture
def isolated_aws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """No credentials from the machine: no files, no instance metadata, no container role."""
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AWS_ROLE_ARN",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    return monkeypatch


def test_s3_secret_for_a_plain_http_endpoint(isolated_aws: pytest.MonkeyPatch) -> None:
    isolated_aws.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    isolated_aws.setenv("AWS_SECRET_ACCESS_KEY", "very-secret")
    config = S3Config(endpoint_url="http://minio:9000", region="eu-west-1", allow_http=True)
    storage = S3Storage(S3Location("lake", "bronze/t"), config)
    statement = storage.secret_sql()
    for part in ("KEY_ID 'AKIDEXAMPLE'", "REGION 'eu-west-1'", "SCOPE 's3://lake'",
                 "ENDPOINT 'minio:9000'", "USE_SSL false", "URL_STYLE 'path'"):  # fmt: skip
        assert part in statement
    assert "SESSION_TOKEN" not in statement
    assert redact.redact("leaked very-secret") == "leaked ***"
    assert storage.uri("x/y.parquet") == "s3://lake/bronze/t/x/y.parquet"
    assert storage.relative("s3://lake/bronze/t/x/y.parquet") == "x/y.parquet"


def test_s3_secret_for_aws_with_a_session_token(isolated_aws: pytest.MonkeyPatch) -> None:
    isolated_aws.setenv("AWS_ACCESS_KEY_ID", "ASIAEXAMPLE")
    isolated_aws.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    isolated_aws.setenv("AWS_SESSION_TOKEN", "token-value")
    statement = S3Storage(S3Location("lake", "p"), S3Config()).secret_sql()
    assert "SESSION_TOKEN 'token-value'" in statement
    assert "ENDPOINT" not in statement  # AWS itself: virtual-hosted style over https
    assert "REGION 'us-east-1'" in statement


def test_s3_without_credentials_fails_clearly(isolated_aws: pytest.MonkeyPatch) -> None:
    with pytest.raises(JobRuntimeError, match="no AWS credentials found"):
        S3Storage(S3Location("lake", "p"), S3Config()).secret_sql()
