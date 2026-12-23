"""Local disk and S3 locations for delta-rs (tables) and pyarrow (change log files).

Credentials are never passed explicitly: delta-rs (object_store) and pyarrow (AWS SDK)
both use the AWS default credential chain, so the same image works with static env vars
(``AWS_ACCESS_KEY_ID``/``AWS_SECRET_ACCESS_KEY``, local MinIO/moto) and with IRSA / web
identity on EKS (``AWS_ROLE_ARN`` + ``AWS_WEB_IDENTITY_TOKEN_FILE``), ECS or instance roles.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import suppress
from urllib.parse import urlparse

import pyarrow.fs as pafs
from deltalake.fs import DeltaStorageHandler

from cdc_applier.config import S3Config


def is_s3(path: str) -> bool:
    return path.startswith("s3://")


def normalize(path: str) -> str:
    """file:// URIs and relative paths become absolute local paths; s3:// stays."""
    if is_s3(path):
        return path.rstrip("/")
    path = path.removeprefix("file://")
    return os.path.abspath(path).rstrip("/") or "/"


def delta_storage_options(path: str, s3: S3Config) -> dict[str, str]:
    if not is_s3(path):
        return {}
    options = {"AWS_REGION": s3.region}
    if s3.endpoint_url:
        options["AWS_ENDPOINT_URL"] = s3.endpoint_url
    if s3.allow_http:
        options["AWS_ALLOW_HTTP"] = "true"
    return options


def arrow_filesystem(path: str, s3: S3Config) -> tuple[pafs.FileSystem, str]:
    """(filesystem, path inside it) for writing plain Parquet files."""
    if not is_s3(path):
        return pafs.LocalFileSystem(), normalize(path)
    kwargs = {"region": s3.region}
    if s3.endpoint_url:
        parsed = urlparse(s3.endpoint_url)
        kwargs["endpoint_override"] = parsed.netloc or parsed.path
        kwargs["scheme"] = parsed.scheme or ("http" if s3.allow_http else "https")
    return pafs.S3FileSystem(**kwargs), path[len("s3://") :].rstrip("/")


def file_remover(path: str, s3: S3Config) -> Callable[[str], None]:
    """Deletes one file below ``path``, given relative to it; a file that is gone already is no error.

    On S3 not with pyarrow: its ``delete_file`` leaves an empty object with the name of the folder.
    """
    if is_s3(path):
        return DeltaStorageHandler(normalize(path), delta_storage_options(path, s3)).delete_file
    root = normalize(path)

    def remove(relative: str) -> None:
        with suppress(FileNotFoundError):
            os.remove(os.path.join(root, relative))

    return remove
