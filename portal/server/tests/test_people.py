"""The settings for people and roles, without a database. integration/test_people.py has one."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from portal_server import people_store
from portal_server.app import create_app
from portal_server.connections import known
from portal_server.connectors import AwayError
from portal_server.database import ChangeError, connect, read_address
from portal_server.people_store import PeopleStore

HOME = "http://localhost:8100/"
SETTINGS = {
    "PORTAL_SIGN_IN_ISSUER": "https://login.example.com",
    "PORTAL_SIGN_IN_CLIENT_ID": "portal",
    "PORTAL_SIGN_IN_CLIENT_SECRET": "a-secret-word",
    "PORTAL_SIGN_IN_ADDRESS": HOME,
    # Nothing listens there.
    "PORTAL_DATABASE": "postgresql://localhost:1/portal",
    "PORTAL_DATABASE_PASSWORD": "another-secret",
}


def test_the_portal_starts_when_the_database_is_away(repository, caplog):
    found = known.connections(SETTINGS, repository)
    app = create_app(repository, repository / "portal/dist/index.html", ["localhost"], found)
    browser = TestClient(app, base_url=HOME)
    assert "does not answer" in caplog.text and "another-secret" not in caplog.text
    kinds = [one["kind"] for one in browser.get("/api/catalog").json()["connections"]]
    assert {"sign_in", "people"} <= set(kinds)
    assert browser.get("/api/sign_in/me").json() == {"person": None}
    assert browser.get("/api/people/roles").status_code == 401


def test_without_the_settings_nothing_is_kept(repository):
    without = {name: value for name, value in SETTINGS.items() if "DATABASE" not in name}
    found = known.connections(without, repository)
    app = create_app(repository, repository / "portal/dist/index.html", ["localhost"], found)
    assert TestClient(app, base_url=HOME).get("/api/people/roles").status_code == 404


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"PORTAL_DATABASE_PASSWORD": ""}, "needs PORTAL_DATABASE_PASSWORD"),
        ({"PORTAL_DATABASE": ""}, "need PORTAL_DATABASE too"),
        (
            {"PORTAL_DATABASE": "", "PORTAL_DATABASE_PASSWORD": "", "PORTAL_FIRST_ADMIN": "x"},
            "need PORTAL_DAT",
        ),
        ({name: "" for name in SETTINGS if "SIGN_IN" in name}, "it needs a sign-in too"),
        ({"PORTAL_DATABASE": "postgresql://localhost:1"}, "must look like"),
    ],
)
def test_with_half_of_the_settings_it_does_not_start(repository, change, why):
    with pytest.raises(ValueError, match=why):
        known.connections({**SETTINGS, **change}, repository)


FAR = "postgresql://db.example.com/portal"
WRONG = {
    "postgresql://portal_app:top-secret@localhost/portal": "must not have password, user",
    "postgresql://localhost/portal?password=top-secret": "must not have password",
    "host=localhost dbname=portal password=top-secret": "must not have password",
    "postgresql://localhost/portal?service=other": "must not have service",
    "postgresql://localhost/portal?hostaddr=10.0.0.1": "must not have hostaddr",
    "postgresql://localhost/portal?options=x": "must not have options",
    "top-secret": "must look like",
    "postgresql:///portal": "must look like",
    FAR: "sslmode=verify-full",
    f"{FAR}?sslmode=require": "sslmode=verify-full",
    "postgresql://localhost,db.example.com/portal": "sslmode=verify-full",
}


@pytest.mark.parametrize("address", WRONG)
def test_an_address_with_a_password_or_without_a_certificate_is_refused(address):
    with pytest.raises(ChangeError, match=WRONG[address]) as error:
        read_address(address)
    assert "top-secret" not in str(error.value)
    with pytest.raises(ChangeError):
        connect({"PORTAL_DATABASE": address, "PORTAL_OWNER_PASSWORD": "x"})


@pytest.mark.parametrize("address", ["postgresql://127.0.0.1:5432/portal", f"{FAR}?sslmode=verify-full"])
def test_a_right_address_is_taken_as_it_is(address):
    assert read_address(address) == address


def test_nobody_waits_longer_than_the_limit_and_what_was_not_started_never_starts(monkeypatch):
    monkeypatch.setattr(people_store, "LIMIT", 0.2)
    store = PeopleStore("", "", [])
    done, go_on = [], threading.Event()

    async def ask():
        slow = [store.ask(go_on.wait) for _ in range(people_store.AT_ONCE)]
        return await asyncio.gather(*slow, store.ask(done.append, "too late"), return_exceptions=True)

    start = time.monotonic()
    answers = asyncio.run(ask())
    assert time.monotonic() - start < 1
    assert all(isinstance(answer, AwayError) for answer in answers)
    go_on.set()
    asyncio.run(store.ask(time.sleep, 0))
    assert done == []
