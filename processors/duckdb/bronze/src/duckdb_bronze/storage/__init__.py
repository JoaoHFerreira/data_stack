"""Lake storages: local disk and S3."""

from __future__ import annotations

from duckdb_bronze.config import LocalLocation, TargetConfig
from duckdb_bronze.storage.base import Storage


def open_storage(target: TargetConfig) -> Storage:
    if isinstance(target.location, LocalLocation):
        from duckdb_bronze.storage.local import LocalStorage

        return LocalStorage(target.location)
    from duckdb_bronze.storage.s3 import S3Storage  # boto3 is only imported for S3 targets

    return S3Storage(target.location, target.s3)


__all__ = ["Storage", "open_storage"]
