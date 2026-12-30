"""The tools that this portal can use, by kind. Not in the package itself: each module needs its shape."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from portal_server import connectors
from portal_server.bring_in import plan as bring_in
from portal_server.build_gold import plan as build_gold
from portal_server.connections import Connection, lake, lineage, oltp, people, quality, sign_in
from portal_server.connections.code_host import CodeHost, Planner
from portal_server.connections.dataviz import Dataviz
from portal_server.connections.monitoring import Monitoring
from portal_server.connections.orchestrator import Orchestrator
from portal_server.connections.query_engine import QueryEngine
from portal_server.connectors import (
    airflow,
    duckdb,
    git,
    github,
    metabase,
    openid_connect,
    prometheus,
    trino,
)
from portal_server.connectors.airflow_files import AirflowFiles
from portal_server.give_data import plan as give_data

Settings = Mapping[str, str]
# mypy proves here that each tool answers what its kind must answer. The databases are in oltp.DATABASES.
ORCHESTRATORS: tuple[Callable[[Settings], connectors.Orchestrator | None], ...] = (airflow.connect,)
DATAVIZ: tuple[Callable[[Settings], connectors.Dataviz | None], ...] = (metabase.connect,)
MONITORING: tuple[Callable[[Settings], connectors.Monitoring | None], ...] = (prometheus.connect,)
QUERY_ENGINES: tuple[Callable[[Settings], connectors.QueryEngine | None], ...] = (
    trino.connect,
    duckdb.connect,
)
CODE_HOSTS: tuple[Callable[[Settings, Path], connectors.CodeHost | None], ...] = (git.connect, github.connect)
SIGN_INS: tuple[Callable[[Settings], connectors.SignIn | None], ...] = (openid_connect.connect,)
# The files of this repository are for Airflow, also when nobody connected a running one.
WRITER: connectors.WritesPipelines = AirflowFiles()
PLANS: Mapping[str, Planner] = {"bring-in": bring_in, "build-gold": build_gold, "give-data": give_data}


def connections(settings: Settings, repository: Path) -> list[Connection]:
    """In the order in which their answers are added. The databases first: they know the place of each
    column."""
    orchestrator = _one(ORCHESTRATORS, settings)
    monitoring = _one(MONITORING, settings)
    dataviz = _one(DATAVIZ, settings)
    engine = query_engine(settings)
    host = _one([lambda each, connect=connect: connect(each, repository) for connect in CODE_HOSTS], settings)
    databases = oltp.connect(settings)
    store = people.connect(settings)
    signing_in = sign_in.connect(settings, SIGN_INS, openid_connect.SETTINGS, store)
    found: list[Connection | None] = [
        databases,
        Orchestrator(orchestrator) if orchestrator else None,
        Monitoring(monitoring, repository) if monitoring else None,
        lineage.connect(settings, repository),
        lake.connect(settings, repository),
        quality.connect(settings, repository),
        Dataviz(dataviz) if dataviz else None,
        QueryEngine(engine, repository) if engine else None,
        CodeHost(host, WRITER, PLANS, databases) if host else None,
        signing_in,
        people.People(store, signing_in, repository) if store and signing_in else None,
    ]
    return [connection for connection in found if connection]


def query_engine(settings: Settings) -> connectors.QueryEngine | None:
    return _one(QUERY_ENGINES, settings)


def _one[T: connectors.Tool](tools: Sequence[Callable[[Settings], T | None]], settings: Settings) -> T | None:
    found = [tool for connect in tools if (tool := connect(settings))]
    if len(found) > 1:
        names = " and ".join(tool.title for tool in found)
        raise ValueError(f"{names} do the same for the portal: give the settings of one of them")
    return found[0] if found else None
