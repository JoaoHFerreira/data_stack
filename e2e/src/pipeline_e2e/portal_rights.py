"""The other side of the keys of the data portal: what the installed tools must refuse them.

A refusal must be about the right: a wrong password or an address that does not answer fails the check. An
attempt that succeeds changes no table: the file it writes has a name that every reader leaves out.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from typing import Any

import psycopg
import pymysql
import requests
import trino.dbapi
import trino.exceptions
from pyarrow.fs import FileSelector, S3FileSystem

from pipeline_e2e.metabase_check import DASHBOARD, TIMEOUT_SECONDS, Dashboard

Environment = Mapping[str, str]
ALL_USERS = "1"
"""The group of Metabase that every user is in, also a key."""


def make_metabase_key(environment: Environment) -> str:
    """A key that can only view the dashboards of Git, made as portal/README.md, "Metabase", says."""
    metabase = Dashboard(environment)
    graph = metabase.call("GET", "/api/collection/graph")
    group = metabase.call("POST", "/api/permissions/group", {"name": "Data portal"})["id"]
    for reader in (ALL_USERS, str(group)):
        graph["groups"].setdefault(reader, {})[str(metabase.collection)] = "read"
    metabase.call("PUT", "/api/collection/graph", {key: graph[key] for key in ("revision", "groups")})
    key = metabase.call("POST", "/api/api-key", {"name": "Data portal", "group_id": group})
    return str(key["unmasked_key"])


def allowed_too_much(environment: Environment, dashboard: Dashboard) -> Iterator[str]:
    """Everything that one of the keys or users may do and must not, or that failed for another reason."""
    lake = _lake(environment)
    bucket = environment["PORTAL_LAKE_URI"].removeprefix("s3://")
    attempts: list[tuple[str, str, Callable[[], object]]] = [
        ("writing to the lake", "ACCESS_DENIED", lambda: _write(lake, f"{bucket}/silver/_portal")),
        ("reading rejected rows", "ACCESS_DENIED", lambda: _read_first(lake, f"{bucket}/quarantine")),
        ("reading how bronze was made", "ACCESS_DENIED", lambda: _read_first(lake, f"{bucket}/_runs/bronze")),
        ("starting a pipeline", "403", lambda: _start_run(environment)),
        ("changing a dashboard", "403", lambda: _rename(environment, dashboard)),
        ("asking Trino about others", "PERMISSION_DENIED", lambda: _ask_trino(environment)),
        ("reading rows of commerce", "permission denied", lambda: _read_postgres(environment)),
        ("reading rows of operations", "command denied", lambda: _read_mysql(environment)),
    ]
    for what, refusal, attempt in attempts:
        if problem := why_not_refused(attempt, refusal):
            yield f"{what} {problem}"


REFUSALS = (
    OSError,
    requests.RequestException,
    psycopg.Error,
    pymysql.Error,
    trino.exceptions.TrinoQueryError,
)


def why_not_refused(attempt: Callable[[], object], refusal: str) -> str | None:
    """None when the attempt failed with the words of a missing right."""
    try:
        attempt()
    except REFUSALS as error:
        return None if refusal in str(error) else f"failed for another reason: {error}"
    return "is allowed"


def _lake(environment: Environment) -> S3FileSystem:
    return S3FileSystem(
        endpoint_override=environment["PORTAL_LAKE_ENDPOINT"],
        access_key=environment["PORTAL_LAKE_ACCESS_KEY"],
        secret_key=environment["PORTAL_LAKE_SECRET_KEY"],
        region="us-east-1",
    )


def _write(lake: S3FileSystem, path: str) -> None:
    with lake.open_output_stream(path) as file:
        file.write(b"The portal must not be able to write this.")


def _read_first(lake: S3FileSystem, folder: str) -> None:
    """The key may list every folder, so it is known that there is a file to refuse."""
    files = [file for file in lake.get_file_info(FileSelector(folder, recursive=True)) if file.is_file]
    if not files:
        raise FileNotFoundError(folder)
    with lake.open_input_stream(files[0].path) as file:
        file.read(1)


def _start_run(environment: Environment) -> None:
    address = f"{environment['PORTAL_AIRFLOW_URL']}/api/v1/dags/commerce__lake_daily/dagRuns"
    login = (environment["PORTAL_AIRFLOW_USER"], environment["PORTAL_AIRFLOW_PASSWORD"])
    requests.post(address, json={}, auth=login, timeout=TIMEOUT_SECONDS).raise_for_status()


def _rename(environment: Environment, dashboard: Dashboard) -> None:
    """To the name that it has."""
    address = f"{environment['PORTAL_METABASE_URL']}/api/dashboard/{dashboard.id}"
    key = {"x-api-key": environment["PORTAL_METABASE_API_KEY"]}
    requests.put(address, json={"name": DASHBOARD}, headers=key, timeout=TIMEOUT_SECONDS).raise_for_status()


def _ask_trino(environment: Environment) -> list[Any]:
    port = int(environment["TRINO_PORT"])
    cursor = trino.dbapi.connect(host="127.0.0.1", port=port, user="portal").cursor()
    cursor.execute("SELECT query FROM system.runtime.queries")
    return list(cursor.fetchall())


def _read_postgres(environment: Environment) -> None:
    with psycopg.connect(
        host="127.0.0.1",
        port=int(environment["COMMERCE_PORT"]),
        dbname="commerce",
        user="catalog_reader",
        password=environment["PORTAL_SOURCES_COMMERCE_PASSWORD"],
    ) as connection:
        connection.execute("SELECT count(*) FROM sales.orders")


def _read_mysql(environment: Environment) -> None:
    connection = pymysql.connect(
        host="127.0.0.1",
        port=int(environment["OPERATIONS_PORT"]),
        database="operations",
        user="catalog_reader",
        password=environment["PORTAL_SOURCES_OPERATIONS_PASSWORD"],
    )
    with closing(connection), connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM shipments")
