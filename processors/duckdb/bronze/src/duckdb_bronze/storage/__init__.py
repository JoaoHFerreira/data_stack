"""Lake storages: local disk and S3."""

from __future__ import annotations

from duckdb_bronze.config import LocalLocation, Location, S3Config
from duckdb_bronze.storage.base import Storage
from duckdb_bronze.storage.local import LocalStorage
from duckdb_bronze.storage.s3 import S3Storage


def open_storage(location: Location, s3: S3Config) -> Storage:
    if isinstance(location, LocalLocation):
        return LocalStorage(location)
    return S3Storage(location, s3)


__all__ = ["Storage", "open_storage"]
