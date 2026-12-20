"""Amazon S3 and S3-compatible stores (MinIO, LocalStack, moto).

DuckDB's ``httpfs`` streams the Parquet files straight to S3 (multipart upload, no local
copy). boto3 lists, copies (server-side) and deletes objects, and resolves credentials with
the AWS default chain: env vars, shared config/profile, web identity (IRSA on EKS), ECS and
EC2 instance roles. The resolved credentials are handed to DuckDB as a temporary secret.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import boto3
import duckdb
from botocore.config import Config as BotoConfig

from duckdb_bronze import extensions, redact, sql
from duckdb_bronze.config import S3Config, S3Location
from duckdb_bronze.errors import JobRuntimeError
from duckdb_bronze.storage.base import Storage

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

log = logging.getLogger(__name__)
SECRET = "bronze_target"  # noqa: S105 - the name of a DuckDB secret, not a password
DELETE_BATCH = 1000  # S3 DeleteObjects limit


class S3Storage(Storage):
    def __init__(self, location: S3Location, config: S3Config) -> None:
        self.bucket = location.bucket
        self.prefix = location.prefix
        self.config = config
        self._session = boto3.session.Session()
        self._client: S3Client = self._session.client(
            "s3",
            endpoint_url=config.endpoint_url,
            region_name=config.region,
            config=BotoConfig(
                s3={"addressing_style": "path" if config.endpoint_url else "auto"},
                retries={"mode": "standard", "max_attempts": 5},
                # S3-compatible stores do not all support the newer default checksums
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    # ------------------------------------------------------------------ paths

    def key(self, rel: str) -> str:
        return f"{self.prefix}/{rel}" if rel else self.prefix

    def uri(self, rel: str = "") -> str:
        return f"s3://{self.bucket}/{self.key(rel)}"

    def relative(self, uri: str) -> str:
        root = self.uri() + "/"
        if not uri.startswith(root):
            raise ValueError(f"{uri} is not under {root}")
        return uri[len(root) :]

    # ------------------------------------------------------------- operations

    def _keys(self, rel: str = "") -> Iterator[str]:
        prefix = self.key(rel) + "/"  # the "/" keeps s3://b/orders from matching orders_v2/
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if not key.endswith("/"):  # skip "directory" marker objects
                    yield key

    def list_files(self) -> list[str]:
        root = self.prefix + "/"
        return sorted(key[len(root) :] for key in self._keys())

    def move_many(self, moves: Sequence[tuple[str, str]]) -> None:
        for src, dst in moves:
            source: Any = {"Bucket": self.bucket, "Key": self.key(src)}
            self._client.copy(source, self.bucket, self.key(dst))
        self.delete([src for src, _ in moves])

    def delete(self, rels: Sequence[str]) -> None:
        self._delete_keys([self.key(rel) for rel in rels])

    def remove_tree(self, rel: str) -> None:
        try:
            self._delete_keys(list(self._keys(rel)))
        except Exception as exc:  # best effort: the "_" prefix hides leftovers from readers
            log.warning("could not remove %s: %s", self.uri(rel), exc)

    def _delete_keys(self, keys: list[str]) -> None:
        for start in range(0, len(keys), DELETE_BATCH):
            batch = keys[start : start + DELETE_BATCH]
            response = self._client.delete_objects(
                Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True}
            )
            errors = response.get("Errors", [])
            if errors:
                raise JobRuntimeError(
                    f"S3 refused to delete {len(errors)} object(s), first: {errors[0]}"
                )

    # ----------------------------------------------------------------- duckdb

    def configure_duckdb(self, con: duckdb.DuckDBPyConnection) -> None:
        extensions.load(con, "httpfs")
        con.execute(self.secret_sql())

    def secret_sql(self) -> str:
        credentials = self._session.get_credentials()
        if credentials is None:
            raise JobRuntimeError(
                "no AWS credentials found: set AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY, "
                "or run with an IAM role (IRSA web identity, ECS or instance profile)"
            )
        frozen = credentials.get_frozen_credentials()
        if not frozen.access_key or not frozen.secret_key:
            raise JobRuntimeError("the AWS credential chain returned incomplete credentials")
        redact.register(frozen.secret_key)
        redact.register(frozen.token)
        params = [
            "TYPE s3",
            f"KEY_ID {sql.literal(frozen.access_key)}",
            f"SECRET {sql.literal(frozen.secret_key)}",
            f"REGION {sql.literal(self.config.region)}",
            f"SCOPE {sql.literal('s3://' + self.bucket)}",
        ]
        if frozen.token:
            params.append(f"SESSION_TOKEN {sql.literal(frozen.token)}")
        if self.config.endpoint_url:
            endpoint = urlsplit(self.config.endpoint_url)
            params.append(f"ENDPOINT {sql.literal(endpoint.netloc)}")
            params.append(f"USE_SSL {'true' if endpoint.scheme == 'https' else 'false'}")
            params.append("URL_STYLE 'path'")
        return f"CREATE OR REPLACE TEMPORARY SECRET {SECRET} ({', '.join(params)})"
