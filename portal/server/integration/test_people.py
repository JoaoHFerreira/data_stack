"""Signing in and giving roles, on a real PostgreSQL. The provider is a stand-in, the people are invented."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from conftest import docker
from fake_provider import CLIENT, SECRET, Provider
from portal_database import APP, OWNER, Server
from portal_server.app import create_app
from portal_server.connections import known
from portal_server.connectors import Person
from portal_server.database import read_changes
from portal_server.people_store import CHANGES_PEOPLE, LEFT, NotAdminError, PeopleStore, RefusedError

HOME = "http://localhost:8100/"
START, ME, END = (f"/api/sign_in/{name}" for name in ("start", "me", "end"))
ROLES, WITHOUT = "/api/people/roles", "/api/people/without_role"
CATALOG = "/api/catalog"
GIVE, TAKE, GONE = (f"/api/people/{name}" for name in ("give", "take", "left"))
ADDRESSES = [
    ("GET", ROLES, None),
    ("GET", WITHOUT, None),
    ("POST", GIVE, {"person": 1, "role": "reader", "domain": "shop"}),
    ("POST", TAKE, {"grant": 1}),
    ("POST", GONE, {"person": 1}),
]
LAST = "This is the last admin. Make somebody else admin first."


@pytest.fixture(scope="module")
def server(start_tool):
    server = Server(start_tool)
    done = server.change()
    assert done.returncode == 0, done.stderr
    return server


@pytest.fixture(autouse=True)
def empty(server):
    with server.connect("postgres") as database:
        database.execute("TRUNCATE portal.role_grant, portal.person RESTART IDENTITY")


@pytest.fixture
def provider():
    provider = Provider()
    yield provider
    provider.stop()


@pytest.fixture
def open_portal(server, provider, tmp_path):
    """A portal that has just started."""
    for folder in ("analytics/tables/silver/shop", "airflow/dags/domains/shop"):
        (tmp_path / folder).mkdir(parents=True)
    settings = {
        "PORTAL_SIGN_IN_ISSUER": provider.issuer,
        "PORTAL_SIGN_IN_CLIENT_ID": CLIENT,
        "PORTAL_SIGN_IN_CLIENT_SECRET": SECRET,
        "PORTAL_SIGN_IN_ADDRESS": HOME,
        "PORTAL_DATABASE": f"postgresql://{server.address}/portal",
        "PORTAL_DATABASE_PASSWORD": server.passwords[APP],
        "PORTAL_FIRST_ADMIN": "first",
    }

    def start(**changes):
        found = known.connections({**settings, **changes}, tmp_path)
        return create_app(tmp_path, tmp_path / "index.html", ["localhost"], found)

    return start


@pytest.fixture
def portal(open_portal):
    return open_portal()


@pytest.fixture
def come_in(provider):
    """A browser of its own, in which this person signed in."""

    def sign_in(app, subject, name="Somebody"):
        browser = TestClient(app, base_url=HOME, follow_redirects=False)
        provider.claims = {"sub": subject, "name": name}
        answer = browser.get(provider.approve(browser.get(START).headers["location"]))
        assert answer.headers["location"] == HOME
        return browser

    return sign_in


def me(browser):
    answer = browser.get(ME)
    assert answer.status_code == 200, answer.text
    return answer.json()["person"]


def send(browser, address, **body):
    answer = browser.post(address, json=body)
    return answer.status_code, answer.json()


def give(browser, person, role, domain="*"):
    assert send(browser, GIVE, person=person, role=role, domain=domain) == (200, {"done": True})


def grants(browser):
    return browser.get(ROLES).json()["roles"]


def test_the_first_admin_gives_a_role_that_counts_at_once_and_after_a_restart(open_portal, come_in):
    app = open_portal()
    admin, ana = come_in(app, "first", "Bo Example"), come_in(app, "ana", "Ana Example")
    assert me(admin) == {
        "number": 1,
        "id": "first",
        "name": "Bo Example",
        "roles": [{"role": "admin", "domain": "*"}],
    }
    assert me(ana) == {"number": 2, "id": "ana", "name": "Ana Example", "roles": []}
    (waiting,) = admin.get(WITHOUT).json()["people"]
    assert (waiting["number"], waiting["id"], waiting["name"]) == (2, "ana", "Ana Example")
    give(admin, 2, "reader", "shop")
    assert me(ana)["roles"] == [{"role": "reader", "domain": "shop"}]
    assert admin.get(WITHOUT).json() == {"people": []}

    after = open_portal()
    assert me(come_in(after, "ana", "Ana New"))["roles"] == [{"role": "reader", "domain": "shop"}]
    assert me(ana)["name"] == "Ana New", "the name of the last sign-in"
    newest, _ = grants(come_in(after, "first"))
    assert {**newest, "granted_at": "", "grant": 0} == {
        "grant": 0,
        "number": 2,
        "id": "ana",
        "name": "Ana New",
        "left_at": None,
        "role": "reader",
        "domain": "shop",
        "granted_by": "Somebody",
        "granted_by_id": "first",
        "granted_at": "",
        "taken_by": None,
        "taken_by_id": None,
        "taken_at": None,
    }
    assert admin.get(ROLES).json()["domains"] == ["*", "shop"]


@pytest.mark.parametrize("asked", ADDRESSES)
def test_every_address_is_only_for_an_admin(portal, come_in, server, asked):
    method, address, body = asked
    admin = come_in(portal, "first")
    for number, role in enumerate(("nothing", "reader", "builder", "approver"), 2):
        other = come_in(portal, role)
        if role != "nothing":
            give(admin, number, role)
        assert other.request(method, address, json=body).status_code == 403
    nobody = TestClient(portal, base_url=HOME)
    # In this order also when the question makes no sense.
    assert nobody.request(method, address, json=body).status_code == 401
    if body:
        assert send(nobody, address)[0] == 401 and send(other, address)[0] == 403
        assert send(admin, address)[0] == 422
        evil = {"Origin": "https://evil.example"}
        assert admin.post(address, json=body, headers=evil).status_code == 403
    with server.connect(OWNER) as database:
        assert database.execute("SELECT count(*) FROM portal.role_grant").fetchone() == (4,)
    right = {TAKE: {"grant": 2}, GONE: {"person": 3}, GIVE: {**(body or {}), "person": 2}}.get(address)
    assert admin.request(method, address, json=right).status_code == 200


def test_these_are_all_the_addresses(portal):
    routers = [getattr(route, "original_router", None) for route in portal.routes]
    paths = {(tuple(route.methods), route.path) for router in routers if router for route in router.routes}
    ours = {(method, address.rsplit("/", 1)[1]) for method, address, _ in ADDRESSES}
    assert {(method, path[1:]) for (method,), path in paths} == ours | {
        ("GET", "start"),
        ("GET", "return"),
        ("GET", "me"),
        ("POST", "end"),
    }


def test_a_role_that_was_taken_away_does_not_count_at_the_next_request(portal, come_in):
    admin, other = come_in(portal, "first"), come_in(portal, "other")
    give(admin, 2, "admin")
    assert other.get(ROLES).status_code == 200
    grant = next(role["grant"] for role in grants(admin) if role["number"] == 2)
    assert send(admin, TAKE, grant=grant) == (200, {"done": True})
    assert other.get(ROLES).status_code == 403
    assert me(other)["roles"] == []
    ended = grants(admin)[-1]
    assert (ended["taken_by"], bool(ended["taken_at"])) == ("Somebody", True), "it stays in the list"
    assert send(admin, TAKE, grant=grant) == (422, {"error": "This role has ended already."})
    give(admin, 2, "admin")
    assert other.get(ROLES).status_code == 200


def test_a_role_opens_the_tables_of_its_domain_until_it_is_taken_away(portal, come_in):
    admin, other = come_in(portal, "first"), come_in(portal, "other")
    assert TestClient(portal, base_url=HOME).get(CATALOG).status_code == 401
    assert admin.get(CATALOG).status_code == other.get(CATALOG).status_code == 403
    give(admin, 2, "reader", "shop")
    assert other.get(CATALOG).json()["domains"] == ["shop"]
    assert admin.get(CATALOG).status_code == 403, "to give a role is not to have one"
    grant = next(role["grant"] for role in grants(admin) if role["number"] == 2)
    assert send(admin, TAKE, grant=grant) == (200, {"done": True})
    assert other.get(CATALOG).status_code == 403


def test_two_admins_with_the_same_name_can_be_told_apart(portal, come_in):
    first, second = come_in(portal, "first", "Bo Example"), come_in(portal, "second", "Bo Example")
    come_in(portal, "ana")
    give(first, 2, "admin")
    give(second, 3, "reader")
    assert send(first, TAKE, grant=3) == (200, {"done": True})
    ended = next(role for role in grants(first) if role["grant"] == 3)
    assert (ended["granted_by"], ended["granted_by_id"]) == ("Bo Example", "second")
    assert (ended["taken_by"], ended["taken_by_id"]) == ("Bo Example", "first")


def test_somebody_who_left_is_out_at_once_and_their_name_does_not_change(portal, come_in, server):
    admin, ana = come_in(portal, "first"), come_in(portal, "ana", "Ana Example")
    give(admin, 2, "reader")
    give(admin, 2, "admin")
    assert send(admin, GONE, person=2) == (200, {"done": True})
    assert ana.get(ROLES).status_code == 401
    assert ana.get(ME).json() == {"person": None}, "the session is gone"
    again = come_in(portal, "ana", "Another Name")
    assert again.get(ME).json() == {"person": None, "problem": LEFT}
    assert all(role["taken_at"] and role["left_at"] for role in grants(admin) if role["number"] == 2)
    with server.connect(OWNER) as database:
        assert database.execute("SELECT name FROM portal.person WHERE person_id = 2").fetchone() == (
            "Ana Example",
        )
    for address, body in ((GONE, {"person": 2}), (GIVE, {"person": 2, "role": "reader", "domain": "*"})):
        assert send(admin, address, **body) == (422, {"error": "This person has left."})


def test_the_page_tells_somebody_who_left_why_they_are_out(portal, come_in):
    admin, ana = come_in(portal, "first"), come_in(portal, "ana")
    send(admin, GONE, person=2)
    assert ana.get(ME).json() == {"person": None, "problem": LEFT}


def test_the_last_admin_stays(portal, come_in):
    admin = come_in(portal, "first")
    assert send(admin, TAKE, grant=1) == (422, {"error": LAST})
    assert send(admin, GONE, person=1) == (422, {"error": LAST})
    assert me(admin)["roles"] == [{"role": "admin", "domain": "*"}]
    come_in(portal, "other")
    give(admin, 2, "admin")
    assert send(admin, TAKE, grant=1) == (200, {"done": True})
    assert me(admin)["roles"] == []


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({"person": 1, "role": "admin", "domain": "*"}, "This person has this role already."),
        ({"person": 1, "role": "admin", "domain": "shop"}, "An admin is always admin of every domain."),
        ({"person": 1, "role": "reader", "domain": "elsewhere"}, "There is no such domain."),
        ({"person": 9, "role": "reader", "domain": "shop"}, "Nobody has this number."),
        ({"person": 1, "role": "owner", "domain": "shop"}, "This cannot be read: role"),
        ({"person": 2**63, "role": "reader", "domain": "shop"}, "This cannot be read: person"),
        (
            {"person": 1, "role": "reader", "domain": "shop", "more": 2},
            "This cannot be read: more",
        ),
    ],
)
def test_what_cannot_be_given_says_why(portal, come_in, body, why):
    status, answer = send(come_in(portal, "first"), GIVE, **body)
    assert status == 422 and answer["error"].startswith(why)


def test_the_setting_for_the_first_admin_is_no_back_door(open_portal, come_in, server):
    admin = come_in(open_portal(), "first")
    app = open_portal(PORTAL_FIRST_ADMIN="second")
    second = come_in(app, "second")
    assert me(second)["roles"] == [], "somebody is admin already"
    with server.connect(OWNER) as database:
        database.execute("UPDATE portal.person SET left_at = now() WHERE person_id = 1")
    assert admin.get(ROLES).status_code == 401
    assert me(come_in(app, "second"))["roles"] == [{"role": "admin", "domain": "*"}], "the way back"
    assert come_in(open_portal(), "first").get(ME).json() == {"person": None, "problem": LEFT}


def test_without_a_name_the_id_is_kept(portal, come_in):
    assert me(come_in(portal, "person-9", ""))["name"] == "person-9"


def test_the_log_has_numbers_and_no_names(portal, come_in, caplog):
    caplog.set_level(logging.DEBUG)
    admin = come_in(portal, "first", "Bo Example")
    come_in(portal, "ana-id", "Ana Example")
    give(admin, 2, "reader", "shop")
    send(admin, TAKE, grant=2)
    give(admin, 2, "builder")
    send(admin, GONE, person=2)
    assert [record.getMessage() for record in caplog.records if record.name == "portal_server"] == [
        "person 1 is the first admin, from PORTAL_FIRST_ADMIN",
        "person 1 gave person 2 the role reader in shop (2)",
        "person 1 took from person 2 the role reader in shop (2)",
        "person 1 gave person 2 the role builder in * (3)",
        "person 1 took from person 2 the role builder in * (3)",
        "person 1 said that person 2 left",
    ]
    assert not any(word in caplog.text for word in ("Example", "ana-id"))


@pytest.fixture
def store(server):
    address = f"postgresql://{server.address}/portal"
    return PeopleStore(address, server.passwords[APP], read_changes(), "first")


@pytest.fixture
def at_once(server):
    """Runs all of them so that each has begun before the first one may go on."""

    def run(*works):
        def result(work):
            try:
                return work()
            except (NotAdminError, RefusedError) as error:
                return type(error)

        waiting = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        with server.connect(OWNER) as holder, ThreadPoolExecutor() as pool:
            holder.execute("SELECT pg_advisory_lock(%s)", (CHANGES_PEOPLE,))
            started = [pool.submit(result, work) for work in works]
            end = time.monotonic() + 2
            while holder.execute(waiting).fetchone() != (len(works),):
                assert time.monotonic() < end, "they do not wait for each other"
                time.sleep(0.02)
            holder.execute("SELECT pg_advisory_unlock(%s)", (CHANGES_PEOPLE,))
            return [each.result() for each in started]

    return run


def test_two_admins_cannot_end_each_other_at_the_same_moment(store, at_once):
    first, second = (store.arrive(Person(id=name, name=name)) for name in ("first", "second"))
    store.give(first, second.number, "admin", "*")
    found = at_once(lambda: store.take(first, 2), lambda: store.take(second, 1))
    assert sorted(map(str, found)) == sorted(map(str, [None, NotAdminError]))
    store.arrive(Person(id="third", name="third"))
    admin = second if found[0] else first
    assert [role["taken_at"] is None for role in store.list_roles(admin)] == [True, False]


def test_two_sign_ins_at_once_write_one_person_and_one_first_admin(store, at_once):
    ana = Person(id="first", name="Ana")
    one, other = at_once(lambda: store.arrive(ana), lambda: store.arrive(ana))
    assert one == other
    assert len(store.list_roles(one)) == 1


def test_a_role_given_while_somebody_waits_can_be_ended(store, server):
    """The one who waits began before it was given, and a role cannot end before that."""
    admin, other = (store.arrive(Person(id=name, name=name)) for name in ("first", "other"))
    with server.connect(OWNER) as holder, ThreadPoolExecutor() as pool:
        holder.execute("SELECT pg_advisory_lock(%s)", (CHANGES_PEOPLE,))
        left = pool.submit(store.left, admin, other.number)
        time.sleep(0.3)
        sql = "INSERT INTO portal.role_grant (person_id, role, granted_by) VALUES (%s, 'reader', %s)"
        holder.execute(sql, (other.number, admin.number))
        holder.execute("SELECT pg_advisory_unlock(%s)", (CHANGES_PEOPLE,))
        left.result()
    assert all(role["taken_at"] for role in store.list_roles(admin) if role["number"] == other.number)


def test_a_number_that_belongs_to_somebody_else_after_a_restore_is_no_session(portal, come_in, server):
    admin = come_in(portal, "first")
    with server.connect("postgres") as database:
        database.execute("UPDATE portal.person SET subject = 'somebody else'")
    assert admin.get(ROLES).status_code == 401


def test_a_database_that_is_silent_closes_everything_that_needs_a_role(
    server, open_portal, come_in, provider
):
    """Paused, it still takes connections and never answers: worse than being gone."""
    app = open_portal()
    admin = come_in(app, "first")
    docker("pause", server.container)
    try:
        asked = [threading.Thread(target=admin.get, args=(ROLES,)) for _ in range(6)]
        for each in asked:
            each.start()
        start = time.monotonic()
        assert admin.get("/api/health").json() == {"status": "ok"}
        assert time.monotonic() - start < 2, "nobody waits for it"
        for each in asked:
            each.join()
        assert admin.get(ROLES).status_code == admin.get(ME).status_code == 503
        assert admin.get(CATALOG).status_code == 503
        other = come_in(open_portal(), "other")
        answer = other.get(ME).json()
        assert answer["person"] is None and "does not answer" in answer["problem"]
    finally:
        docker("unpause", server.container)
    assert admin.get(ROLES).status_code == 200, "the session is still there"


def test_tables_that_are_older_or_newer_stop_the_start_and_close_a_running_portal(
    server, open_portal, come_in, caplog
):
    app = open_portal()
    admin = come_in(app, "first")
    with server.connect(OWNER) as database:
        database.execute("INSERT INTO portal.schema_change (name, fingerprint) VALUES ('9999_new.sql', 'x')")
        try:
            with pytest.raises(ValueError, match="older or newer"):
                open_portal()
            answer = admin.get(ROLES)
            assert answer.status_code == 503 and "older or newer" in answer.json()["error"]
        finally:
            database.execute("DELETE FROM portal.schema_change WHERE name = '9999_new.sql'")
    assert admin.get(ROLES).status_code == 200


def test_tables_from_before_this_portal_stop_the_start(start_tool, open_portal):
    old = Server(start_tool)
    with old.connect(OWNER) as database:
        database.execute("CREATE SCHEMA portal; GRANT USAGE ON SCHEMA portal TO portal_app")
        for sql in ("SELECT 1", "CREATE TABLE portal.schema_change (name text, fingerprint text)"):
            database.execute(sql)
            with pytest.raises(ValueError, match="Run portal-database"):
                open_portal(
                    PORTAL_DATABASE=f"postgresql://{old.address}/portal",
                    PORTAL_DATABASE_PASSWORD=old.passwords[APP],
                )
