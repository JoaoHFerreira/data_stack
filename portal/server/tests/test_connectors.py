"""What every connector must do, asked of each tool in the same way. A new tool gets a line in TOOLS.

What only one tool does is in the test of that tool. The real tools are asked in server/integration/.
"""

from __future__ import annotations

import ast
import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from portal_server import connectors
from portal_server.connections import LIMIT, known, oltp
from portal_server.connectors import (
    AwayError,
    airflow,
    duckdb,
    git,
    github,
    metabase,
    openid_connect,
    prometheus,
    trino,
)
from portal_server.pipelines import SYSTEMS

SOURCE = Path(connectors.__file__).parent
SECRET = "a-secret-word"
# What several tools share, and what writes files and asks nobody.
NO_TOOL = {"__init__", "names", "object_store", "airflow_files", "git", "branches"}


def engine(tool):
    query = tool.registered()
    while query.is_running:
        query.advance()


def first_database(settings):
    found = oltp.connect(settings)
    return found and found.databases[0]


def names_of(kind):
    settings = {"PORTAL_SOURCES": f"{kind}://names@{{}}/shop", "PORTAL_SOURCES_PASSWORD": SECRET}
    return first_database, settings, lambda tool: tool.tables()


AIRFLOW = {"PORTAL_AIRFLOW_URL": "http://{}", "PORTAL_AIRFLOW_PASSWORD": SECRET}
METABASE = {"PORTAL_METABASE_URL": "http://{}", "PORTAL_METABASE_API_KEY": SECRET}
GITHUB = {
    "PORTAL_GITHUB_REPOSITORY": "shop/data",
    "PORTAL_GITHUB_API": "http://{}",
    "PORTAL_GITHUB_TOKEN": SECRET,
}
LAKE = {
    "PORTAL_LAKE_URI": "s3://lake",
    "PORTAL_LAKE_ENDPOINT": "http://{}",
    "PORTAL_LAKE_ACCESS_KEY": "reader",
    "PORTAL_LAKE_SECRET_KEY": SECRET,
}
SIGN_IN = {
    "PORTAL_SIGN_IN_ISSUER": "http://{}",
    "PORTAL_SIGN_IN_CLIENT_ID": "portal",
    "PORTAL_SIGN_IN_CLIENT_SECRET": SECRET,
}
TOOLS = {
    "airflow": (airflow.connect, AIRFLOW, lambda tool: tool.pipelines({"shop__daily"})),
    "github": (lambda settings: github.connect(settings, SOURCE), GITHUB, lambda tool: tool.proposals()),
    "metabase": (metabase.connect, METABASE, lambda tool: tool.links({"Sales"})),
    "prometheus": (prometheus.connect, {"PORTAL_PROMETHEUS_URL": "http://{}"}, lambda tool: tool.look()),
    "trino": (trino.connect, {"PORTAL_TRINO_URL": "http://{}"}, engine),
    "duckdb": (duckdb.connect, {"PORTAL_DUCKDB": "yes", **LAKE}, engine),
    "openid_connect": (openid_connect.connect, SIGN_IN, lambda tool: asyncio.run(tool.start(None, "/"))),
    "postgres": names_of("postgres"),
    "mysql": names_of("mysql"),
}
"""How to connect, the settings with {} for the address, and one question of the kind."""
WITH_PASSWORD_OVER_HTTP = ("airflow", "github", "metabase", "openid_connect")


def tool_at(name, address):
    connect, settings, ask = TOOLS[name]
    return connect({key: value.replace("{}", address) for key, value in settings.items()}), ask


@pytest.fixture
def website():
    """Answers every question with `code` and a page of a web site, as a wrong address does."""

    class Handler(BaseHTTPRequestHandler):
        code, asked = 200, 0

        def answer(self):
            type(self).asked += 1
            self.send_response(self.code)
            self.send_header("Location", "/somewhere-else")
            self.send_header("Content-Length", "6")
            self.end_headers()
            self.wfile.write(b"<html>")

        do_GET = do_POST = do_HEAD = do_DELETE = answer  # noqa: N815

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.address = f"127.0.0.1:{server.server_port}"
    yield Handler
    server.shutdown()
    server.server_close()


def test_every_tool_that_the_portal_knows_is_tested_here():
    modules = {path.stem for path in SOURCE.glob("*.py")} - NO_TOOL
    assert modules == set(TOOLS)
    listed = [*known.ORCHESTRATORS, *known.DATAVIZ, *known.MONITORING, *known.QUERY_ENGINES, *known.SIGN_INS]
    listed += oltp.DATABASES.values()
    listed += [connect for connect in known.CODE_HOSTS if connect is not git.connect]
    assert {make.__module__.rpartition(".")[2] for make in listed} == modules


@pytest.mark.parametrize("name", TOOLS)
def test_without_settings_it_is_not_connected(name):
    assert TOOLS[name][0]({}) is None


@pytest.mark.parametrize("name", TOOLS)
def test_a_tool_that_does_not_answer_says_so_in_time_and_without_a_secret(name, caplog):
    tool, ask = tool_at(name, "127.0.0.1:9")
    start = time.monotonic()
    with pytest.raises(AwayError) as error:
        ask(tool)
    assert time.monotonic() - start < LIMIT
    assert "does not answer" in str(error.value)
    assert "127.0.0.1" not in str(error.value)
    assert SECRET not in str(error.value) + caplog.text


@pytest.mark.parametrize("name", set(TOOLS) - {"postgres", "mysql"})
def test_an_answer_of_something_else_is_away(name, website):
    tool, ask = tool_at(name, website.address)
    with pytest.raises(AwayError) as error:
        ask(tool)
    assert website.address not in str(error.value)


@pytest.mark.parametrize("name", WITH_PASSWORD_OVER_HTTP)
def test_a_password_goes_to_one_address_only(name, website):
    website.code = 302
    tool, ask = tool_at(name, website.address)
    with pytest.raises(AwayError):
        ask(tool)
    assert website.asked == 1


@pytest.mark.parametrize("name", TOOLS)
def test_it_has_a_name_for_a_person(name):
    tool, _ = tool_at(name, "127.0.0.1:9")
    assert tool.title.lower().replace(" ", "_").startswith(name)


def test_a_database_has_the_name_that_the_pipelines_give_it():
    """Else a table of a database is not the source of the pipeline that reads it."""
    for kind, title in SYSTEMS.items():
        assert tool_at(kind, "127.0.0.1:9")[0].title == title


def imported(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            yield node.module or ""
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def test_a_connector_does_not_know_our_tables():
    """`from portal_server import catalog` counts too."""
    for path in SOURCE.glob("*.py"):
        ours = {name for name in imported(path) if name.startswith("portal_server.")}
        assert all(name.startswith("portal_server.connectors") for name in ours), f"{path.name}: {ours}"


def test_two_tools_of_one_kind_are_refused(repository, tmp_path):
    settings = {
        "PORTAL_TRINO_URL": "http://localhost:8080",
        "PORTAL_DUCKDB": "yes",
        "PORTAL_LAKE_URI": str(tmp_path),
    }
    with pytest.raises(ValueError, match="Trino and DuckDB do the same"):
        known.connections(settings, repository)
