from __future__ import annotations

import shutil

import pytest
from fastapi.testclient import TestClient

from conftest import answered
from portal_server.app import create_app


@pytest.fixture
def client(repository):
    app = create_app(repository, repository / "portal/dist/index.html", ["localhost"])
    return TestClient(app, base_url="http://localhost")


def test_the_page_knows_that_it_comes_from_the_server(client):
    answer = client.get("/")
    assert answer.text.startswith('<!doctype html><html data-server="yes" lang="en">')
    assert "connect-src 'self'" in answer.headers["Content-Security-Policy"]


def test_the_catalog_says_what_is_connected_and_is_read_again_each_time(client, repository):
    before = client.get("/api/catalog").json()
    assert answered(before) == ["files"]
    assert before["version"] is None, "this copy is not in Git"
    path = repository / "analytics/tables/silver/shop/orders.yaml"
    path.write_text(path.read_text().replace("One row per order", "Changed"))
    after = client.get("/api/catalog").json()
    assert "Changed" in [table["meaning"] for table in after["tables"]]


def test_without_the_repository_it_says_what_is_wrong(client, repository):
    shutil.rmtree(repository / "airflow")
    answer = client.get("/api/catalog")
    assert answer.status_code == 503
    assert "not a copy of the repository" in answer.json()["error"]
    assert client.get("/api/health").json() == {"status": "ok"}


def test_without_a_built_page_it_says_how_to_build_it(client, repository):
    (repository / "portal/dist/index.html").unlink()
    assert "make -C portal build" in client.get("/").json()["error"]


def test_another_name_is_refused(client):
    assert client.get("/api/catalog", headers={"Host": "evil.example"}).status_code == 400
