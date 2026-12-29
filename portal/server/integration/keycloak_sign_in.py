"""One person signs in at a real provider, through its own page. portal/integration/keycloak.sh starts it.

Not named test_*: the other tests of this folder must be over first, and it needs that script. Without it this
fails, and is not skipped.
"""

from __future__ import annotations

import html
import os
import re
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from portal_server.app import create_app
from portal_server.connections import known
from portal_server.connectors import openid_connect

REPOSITORY = Path(__file__).resolve().parents[3]
HOME = "http://localhost:8100/"
START, ME, END = (f"/api/sign_in/{name}" for name in ("start", "me", "end"))
NOBODY = {"person": None}


@pytest.fixture
def portal():
    settings = {
        "PORTAL_SIGN_IN_ISSUER": os.environ["KEYCLOAK_ISSUER"],
        "PORTAL_SIGN_IN_CLIENT_ID": "portal",
        "PORTAL_SIGN_IN_CLIENT_SECRET": os.environ["KEYCLOAK_CLIENT_SECRET"],
        "PORTAL_SIGN_IN_ADDRESS": HOME,
    }

    def open_with(**changes):
        found = known.connections({**settings, **changes}, REPOSITORY)
        app = create_app(REPOSITORY, REPOSITORY / "portal/dist/index.html", ["localhost"], found)
        return TestClient(app, base_url=HOME, follow_redirects=False)

    return open_with


@pytest.fixture
def person():
    """The browser of somebody, on the pages of the provider."""
    # Like a browser: `localhost` gets a `Secure` cookie also without https.
    cookies = CookieJar(DefaultCookiePolicy(secure_protocols=("https", "http")))
    with httpx2.Client(cookies=cookies, trust_env=False, timeout=30) as browser:
        yield browser


def fill_in(person, address, password):
    page = person.get(address)
    assert page.status_code == 200, page.text
    form = re.search(r'<form[^>]*\baction="([^"]+)"', page.text)
    assert form, "no page to sign in"
    return person.post(html.unescape(form[1]), data={"username": "ana", "password": password})


def test_somebody_signs_in_at_the_page_of_the_provider_and_out(portal, person):
    browser = portal()
    answer = fill_in(person, browser.get(START).headers["location"], os.environ["KEYCLOAK_PASSWORD"])
    back = answer.headers["location"]
    assert back.startswith(f"{HOME}api/sign_in/return?")
    assert browser.get(back).headers["location"] == HOME
    assert browser.get(ME).json() == {"person": {"name": "Ana Example"}}
    assert browser.post(END, json={}).json() == NOBODY
    assert browser.get(ME).json() == NOBODY
    # The provider still knows this browser, as the page says: no password the second time.
    again = person.get(browser.get(START).headers["location"])
    assert again.status_code == 302
    browser.get(again.headers["location"])
    assert browser.get(ME).json() == {"person": {"name": "Ana Example"}}


def test_a_wrong_password_stays_at_the_provider(portal, person):
    answer = fill_in(person, portal().get(START).headers["location"], "not-the-password")
    assert answer.status_code == 200
    assert "location" not in answer.headers


def test_a_portal_with_a_wrong_secret_signs_nobody_in(portal, person):
    browser = portal(PORTAL_SIGN_IN_CLIENT_SECRET="not-the-secret")
    answer = fill_in(person, browser.get(START).headers["location"], os.environ["KEYCLOAK_PASSWORD"])
    browser.get(answer.headers["location"])
    assert browser.get(ME).json() == {**NOBODY, "problem": openid_connect.NOT_RIGHT}
