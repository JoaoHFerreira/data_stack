"""Metabase, the image that analytics/ pins, read with the key that the portal gets.

The dashboards are the names of analytics/dashboards in this repository. Metabase is set up as its chart
does it: one administrator, the collection "From Git", and "All Users" set to View on it
(analytics/README.md). A group that may only view the collection gets a key: that key reads and cannot
change a dashboard.
"""

from __future__ import annotations

import json
import shutil
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import answered, away
from portal_server.app import create_app
from portal_server.connections.known import connections

ROOT = Path(__file__).resolve().parents[3]
PAGE = ROOT / "portal/dist/index.html"
ADMIN = {"email": "admin@example.com", "password": "only-for-this-test-1"}
COLLECTION = "From Git"
ALL_USERS = "1"
STARTUP_SECONDS = 600
SHOP = "Sales and deliveries"
WRONG_KEY = "mb_portal_test_wrong_key"


def _image() -> str:
    image = yaml.safe_load((ROOT / "k8s/charts/metabase/values.yaml").read_text())["image"]
    return f"{image['repository']}:{image['tag']}"


def _dashboard_names() -> list[str]:
    paths = (ROOT / "analytics/dashboards").glob("*/*.yaml")
    return sorted(yaml.safe_load(path.read_text())["name"] for path in paths)


class Client:
    """Metabase's HTTP API as one identity: the administrator's session, or a key."""

    def __init__(self, base: str, session: str = "", key: str = "") -> None:
        self.base, self.session, self.key = base, session, key

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        """The status and the answer. An error answer comes back as its text: it is not raised."""
        headers = {"Content-Type": "application/json"}
        if self.session:
            headers["X-Metabase-Session"] = self.session
        if self.key:
            headers["x-api-key"] = self.key
        data = None if body is None else json.dumps(body).encode()
        call = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(call, timeout=60) as answer:  # noqa: S310
                raw = answer.read()
                return answer.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode(errors="replace")


def _until_it_answers(base: str) -> None:
    end = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < end:
        try:
            if Client(base).call("GET", "/api/health")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(3)
    pytest.fail(f"Metabase did not answer in {STARTUP_SECONDS} s")


@dataclass
class Instance:
    base: str
    admin: Client
    git: int
    """The id of the collection From Git."""
    ids: dict[str, int]
    """Name -> id of each dashboard of Git, made by the administrator."""
    decoy: int
    """A dashboard with the same name as the first one, in the root collection."""
    scratch: int
    """A dashboard of Git that nobody but the administrator should change."""
    viewer_key: str


@pytest.fixture(scope="module")
def metabase(start_tool) -> Iterator[Instance]:
    address = start_tool(
        _image(),
        3000,
        env={"MB_DB_FILE": "/tmp/metabase.db", "MB_ANON_TRACKING_ENABLED": "false", "JAVA_OPTS": "-Xmx768m"},
        memory="2g",
    )
    base = f"http://{address}"
    _until_it_answers(base)
    token = Client(base).call("GET", "/api/session/properties")[1]["setup-token"]
    user = {**ADMIN, "first_name": "Data", "last_name": "Stack"}
    prefs = {"site_name": "Data stack", "allow_tracking": False}
    session = Client(base).call("POST", "/api/setup", {"token": token, "user": user, "prefs": prefs})[1]["id"]
    admin = Client(base, session=session)
    git = admin.call("POST", "/api/collection", {"name": COLLECTION})[1]["id"]
    ids = {}
    for name in _dashboard_names():
        ids[name] = admin.call("POST", "/api/dashboard", {"name": name, "collection_id": git})[1]["id"]
    decoy = admin.call("POST", "/api/dashboard", {"name": SHOP, "collection_id": None})[1]["id"]
    scratch = admin.call("POST", "/api/dashboard", {"name": "Scratch", "collection_id": git})[1]["id"]
    group = admin.call("POST", "/api/permissions/group", {"name": "Portal viewers"})[1]["id"]
    made = admin.call("POST", "/api/api-key", {"name": "portal", "group_id": group})[1]
    # View on From Git for All Users (every user is in it) and for the viewers: then nobody can write there.
    _, graph = admin.call("GET", "/api/collection/graph")
    groups = {number: dict(rights) for number, rights in graph["groups"].items()}
    groups.setdefault(ALL_USERS, {})[str(git)] = "read"
    groups[str(group)] = {str(git): "read"}
    status, _ = admin.call("PUT", "/api/collection/graph", {"revision": graph["revision"], "groups": groups})
    assert status == 200
    yield Instance(base, admin, git, ids, decoy, scratch, made["unmasked_key"])


def portal(base: str, key: str = "", metabase_url: str = "") -> TestClient:
    settings = {"PORTAL_METABASE_URL": metabase_url or base, "PORTAL_METABASE_API_KEY": key}
    found = connections(settings, ROOT)
    return TestClient(create_app(ROOT, PAGE, ["localhost"], found), base_url="http://localhost")


def catalog(client: TestClient) -> tuple[dict, dict]:
    content = client.get("/api/catalog").json()
    return {table["id"]: table for table in content["tables"]}, content


def test_each_dashboard_links_to_its_id_in_from_git(metabase):
    found, content = catalog(portal(metabase.base, metabase.viewer_key))
    assert "dataviz" in answered(content)
    assert "dataviz" not in away(content)
    link = f"{metabase.base}/dashboard/{metabase.ids[SHOP]}"
    for table in ("gold-commerce-daily-sales", "gold-commerce-product-sales"):
        assert found[table]["dashboards"] == [{"name": SHOP, "link": link}]
    assert found["gold-commerce-delivery-performance"]["dashboards"] == [{"name": SHOP, "link": link}]
    assert found["silver-commerce-orders"]["dashboards"] == []
    assert metabase.decoy != metabase.ids[SHOP]


def test_a_dashboard_metabase_does_not_have_has_no_link(metabase, tmp_path):
    """A file that no dashboard in Metabase has: its name is shown, and no link is made up."""
    for part in (
        "airflow/dags/domains",
        "analytics/tables",
        "analytics/dashboards",
        "cdc/connectors/instances",
    ):
        shutil.copytree(ROOT / part, tmp_path / part)
    (tmp_path / "docs").mkdir()
    shutil.copy2(ROOT / "docs/business-rules.md", tmp_path / "docs/business-rules.md")
    (tmp_path / "analytics/dashboards/commerce/returns.yaml").write_text(
        "name: Returns\ncards:\n  - name: Count\n    sql: SELECT count(*) FROM gold_commerce.daily_sales\n"
    )
    settings = {"PORTAL_METABASE_URL": metabase.base, "PORTAL_METABASE_API_KEY": metabase.viewer_key}
    app = create_app(tmp_path, PAGE, ["localhost"], connections(settings, tmp_path))
    found, _ = catalog(TestClient(app, base_url="http://localhost"))
    dashboards = {item["name"]: item for item in found["gold-commerce-daily-sales"]["dashboards"]}
    assert dashboards["Returns"] == {"name": "Returns", "link": None}
    assert dashboards[SHOP]["link"] == f"{metabase.base}/dashboard/{metabase.ids[SHOP]}"


def test_a_view_only_key_reads_and_cannot_change_a_dashboard(metabase):
    viewer = Client(metabase.base, key=metabase.viewer_key)
    status, _ = viewer.call("GET", f"/api/dashboard/{metabase.ids[SHOP]}")
    assert status == 200
    status, found = viewer.call("GET", "/api/search?models=dashboard&q=Scratch")
    assert status == 200
    assert any(item["id"] == metabase.scratch for item in found["data"])
    path = f"/api/dashboard/{metabase.scratch}"
    status, _ = viewer.call("PUT", path, {"name": "Renamed"})
    assert status == 403
    status, _ = viewer.call("POST", "/api/dashboard", {"name": "Made", "collection_id": metabase.git})
    assert status == 403
    _, scratch = metabase.admin.call("GET", f"/api/dashboard/{metabase.scratch}")
    assert scratch["name"] == "Scratch"


def test_the_administrator_can_rename_it_so_the_refusal_is_the_key(metabase):
    path = f"/api/dashboard/{metabase.scratch}"
    status, _ = metabase.admin.call("PUT", path, {"name": "Renamed"})
    assert status == 200
    status, _ = metabase.admin.call("PUT", path, {"name": "Scratch"})
    assert status == 200


def test_a_refused_key_is_said_and_neither_the_key_nor_the_address_is_shown(metabase):
    client = portal(metabase.base, WRONG_KEY)
    found, content = catalog(client)
    assert away(content) == {"dataviz": "Metabase refuses the key of the portal."}
    assert "dataviz" not in answered(content)
    assert found["gold-commerce-daily-sales"]["dashboards"] == [{"name": SHOP}]
    shown = client.get("/api/catalog").text
    assert WRONG_KEY not in shown
    assert metabase.base not in shown


def test_a_metabase_that_does_not_answer_is_said_and_the_names_stay(metabase):
    client = portal(metabase.base, metabase.viewer_key, metabase_url="http://127.0.0.1:9")
    found, content = catalog(client)
    assert away(content) == {"dataviz": "Metabase does not answer."}
    assert found["gold-commerce-daily-sales"]["dashboards"] == [{"name": SHOP}]
    assert "127.0.0.1:9" not in client.get("/api/catalog").text
