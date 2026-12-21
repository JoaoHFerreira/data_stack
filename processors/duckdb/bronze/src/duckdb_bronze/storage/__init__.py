"""Lake storages: local disk and S3."""

from __future__ import annotations

from duckdb_bronze.config import LocalLocation, TargetConfig
from duckdb_bronze.storage.base import Storage
from duckdb_bronze.storage.local import LocalStorage
from duckdb_bronze.storage.s3 import S3Storage


def open_storage(target: TargetConfig) -> Storage:
    if isinstance(target.location, LocalLocation):
        return LocalStorage(target.location)
    return S3Storage(target.location, target.s3)


__all__ = ["Storage", "open_storage"]
