"""Signing in with a provider of the test: the way through, and everything that must be refused."""

from __future__ import annotations

import logging
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from joserfc.jwk import RSAKey

from fake_provider import CLIENT, SECRET, Provider, secret_key
from portal_server.app import create_app
from portal_server.connections import known, sign_in
from portal_server.connectors import openid_connect

HOME = "http://localhost:8100/"
START, RETURN, ME, END = (f"/api/sign_in/{name}" for name in ("start", "return", "me", "end"))
NOBODY = {"person": None}


@pytest.fixture
def provider():
    provider = Provider()
    yield provider
    provider.stop()


def settings_of(issuer, **more):
    return {
        "PORTAL_SIGN_IN_ISSUER": issuer,
        "PORTAL_SIGN_IN_CLIENT_ID": CLIENT,
        "PORTAL_SIGN_IN_CLIENT_SECRET": SECRET,
        "PORTAL_SIGN_IN_ADDRESS": HOME,
        **more,
    }


@pytest.fixture
def app(provider, repository):
    found = known.connections(settings_of(provider.issuer), repository)
    return create_app(repository, repository / "portal/dist/index.html", ["localhost", "127.0.0.1"], found)


def browser_of(app, address=HOME):
    return TestClient(app, base_url=address, follow_redirects=False)


@pytest.fixture
def browser(app):
    return browser_of(app)


def go_home(answer):
    assert (answer.status_code, answer.headers["location"]) == (302, HOME)


def sign_in_with(browser, provider):
    go_home(browser.get(provider.approve(browser.get(START).headers["location"])))
    return browser.get(ME).json()


def refused(browser, provider, sentence=openid_connect.NOT_RIGHT):
    assert sign_in_with(browser, provider) == {**NOBODY, "problem": sentence}
    assert browser.get(ME).json() == NOBODY, "the sentence is shown once"


def test_somebody_signs_in_and_out(browser, provider):
    assert browser.get(ME).json() == NOBODY
    assert sign_in_with(browser, provider) == {"person": {"name": "Ana Example"}}
    name = browser.cookies["portal_session"]
    assert browser.post(END, json={}).json() == NOBODY
    assert browser.get(ME).json() == NOBODY
    # Not only the cookie is gone.
    browser.cookies.set("portal_session", name)
    assert browser.get(ME).json() == NOBODY


def test_only_the_id_and_the_name_are_kept_and_nothing_is_logged(browser, provider, app, caplog):
    caplog.set_level(logging.DEBUG)
    answers = [browser.get(START)]
    back = provider.approve(answers[0].headers["location"])
    answers += [browser.get(back), browser.get(ME), browser.get("/api/catalog")]
    shown = "".join(answer.text + str(answer.headers) for answer in answers[1:])
    (session,) = sessions_of(app)._all.values()
    assert session.person.model_dump() == {"id": "person-7", "name": "Ana Example"}
    assert session.started == {}
    code = parse_qs(urlsplit(back).query)["code"][0]
    for secret in ("ana@example.com", "an-access-token", "eyJ", code, SECRET):
        assert secret not in shown + str(session)
    ours = "".join(record.getMessage() for record in caplog.records if record.name == "portal_server")
    assert "Ana" not in ours + caplog.text
    assert (
        "person-7" not in caplog.text and "an-access-token" not in caplog.text and SECRET not in caplog.text
    )


def sessions_of(app):
    """The store, by the way that a request takes."""
    route = next(route for route in all_routes(app) if getattr(route, "path", "").endswith("/me"))
    return route.endpoint.__self__._sessions


def all_routes(app):
    for route in app.routes:
        original = getattr(route, "original_router", None)
        yield from original.routes if original else [route]


def test_it_asks_for_no_more_than_a_name(browser):
    asked = parse_qs(urlsplit(browser.get(START).headers["location"]).query)
    assert asked["scope"] == ["openid profile"]
    assert asked["redirect_uri"] == ["http://localhost:8100/api/sign_in/return"]
    assert {"state", "nonce", "code_challenge"} <= set(asked)


def test_the_cookie_is_for_this_server_only_and_ends(browser, provider):
    answer = browser.get(START)
    started = answer.headers["set-cookie"].lower()
    back = provider.approve(answer.headers["location"])
    done = browser.get(back).headers["set-cookie"].lower()
    for cookie in (started, done):
        assert {"httponly", "samesite=lax", "path=/api/sign_in"} <= set(cookie.split("; "))
        assert "secure" not in cookie, "localhost has no https"
    assert started.split(";")[0] != done.split(";")[0], "a new name for the one who signed in"
    assert "max-age=600" in started or "max-age=599" in started
    assert "max-age=28800" in done or "max-age=28799" in done


@pytest.mark.parametrize("claims", [{"name": None}, {"name": ""}, {"name": ["Ana"]}])
def test_without_a_name_nothing_else_is_shown(browser, provider, claims):
    provider.claims = {**claims, "preferred_username": "ana@example.com"}
    assert sign_in_with(browser, provider) == {"person": {"name": "Signed in"}}


WRONG_CLAIMS = {
    "another issuer": {"iss": "https://evil.example"},
    "another audience": {"aud": "another-program"},
    "for this and for another program, without saying for whom": {"aud": [CLIENT, "another-program"]},
    "another nonce": {"nonce": "of-another-sign-in"},
    "no nonce": {"nonce": None},
    "no audience": {"aud": None},
    "no issuer": {"iss": None},
    "no end": {"exp": None},
    "nobody": {"sub": None},
}


@pytest.mark.parametrize("wrong", WRONG_CLAIMS)
def test_a_token_that_is_not_for_us_is_refused(browser, provider, wrong):
    provider.claims = WRONG_CLAIMS[wrong]
    refused(browser, provider)


def test_an_ended_token_is_refused_after_one_minute(browser, provider):
    provider.claims = {"exp": int(time.time()) - 50}
    assert sign_in_with(browser, provider)["person"]
    browser.post(END, json={})
    provider.claims = {"exp": int(time.time()) - 65}
    refused(browser, provider)


def test_a_signature_of_another_key_is_refused(browser, provider):
    provider.signed_with = RSAKey.generate_key(2048)
    refused(browser, provider)


def test_a_token_without_a_signature_is_refused(browser, provider):
    provider.header = {"alg": "none"}
    refused(browser, provider)


def test_a_signature_with_a_shared_secret_is_refused_also_when_the_provider_offers_it(browser, provider):
    provider.header, provider.signed_with = {"alg": "HS256"}, secret_key()
    refused(browser, provider)
    # Also when it gives that key to everybody.
    provider.header["kid"] = "shared"
    provider.more_keys = [{**secret_key().as_dict(private=True), "kid": "shared"}]
    refused(browser, provider)


def test_an_answer_without_a_token_about_the_person_is_refused(browser, provider):
    provider.token = {"id_token": None}
    refused(browser, provider)


@pytest.mark.parametrize("state", ["", "&state=", "&state=another"])
def test_a_wrong_state_is_refused(browser, provider, state):
    back = provider.approve(browser.get(START).headers["location"])
    go_home(browser.get(back.partition("&state=")[0] + state))
    assert browser.get(ME).json() == {**NOBODY, "problem": openid_connect.TOO_OLD}
    assert "/token" not in provider.asked


def test_a_state_works_once(browser, provider):
    back = provider.approve(browser.get(START).headers["location"])
    browser.get(back)
    asked = provider.asked.count("/token")
    go_home(browser.get(back))
    again = browser.get(ME).json()
    assert again == {"person": {"name": "Ana Example"}, "problem": openid_connect.TOO_OLD}
    assert provider.asked.count("/token") == asked


def test_a_failed_sign_in_cannot_be_tried_again_with_the_same_state(browser, provider):
    back = provider.approve(browser.get(START).headers["location"])
    provider.claims = {"nonce": "another"}
    browser.get(back)
    provider.claims = {}
    browser.get(ME)
    browser.get(back)
    assert browser.get(ME).json() == {**NOBODY, "problem": openid_connect.TOO_OLD}


def test_a_state_of_another_browser_is_refused(app, browser, provider):
    """Else somebody can be signed in, without noticing, as the person who sent them the link."""
    back = provider.approve(browser.get(START).headers["location"])
    other = browser_of(app)
    go_home(other.get(back))
    assert other.get(ME).json() == {**NOBODY, "problem": openid_connect.TOO_OLD}
    other.get(START)
    go_home(other.get(back))
    assert other.get(ME).json() == {**NOBODY, "problem": openid_connect.TOO_OLD}


def test_a_started_sign_in_lives_ten_minutes(browser, provider, monkeypatch):
    now = time.time()
    for minutes, sentence in ((9, None), (11, openid_connect.TOO_OLD)):
        monkeypatch.setattr(time, "time", lambda: now)
        back = provider.approve(browser.get(START).headers["location"])
        monkeypatch.setattr(time, "time", lambda minutes=minutes: now + minutes * 60)
        # The cookie of the test ends by the real clock.
        browser.get(back)
        assert browser.get(ME).json().get("problem") == sentence
        browser.post(END, json={})


def test_somebody_who_is_signed_in_has_ten_minutes_too(browser, provider, monkeypatch):
    sign_in_with(browser, provider)
    back = provider.approve(browser.get(START).headers["location"])
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 11 * 60)
    browser.get(back)
    assert browser.get(ME).json() == {"person": {"name": "Ana Example"}, "problem": openid_connect.TOO_OLD}


def test_being_signed_in_ends_after_eight_hours(browser, provider, monkeypatch):
    sign_in_with(browser, provider)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 8 * 3600 - 60)
    assert browser.get(ME).json()["person"]
    monkeypatch.setattr(time, "time", lambda: now + 8 * 3600 + 60)
    assert browser.get(ME).json() == NOBODY


@pytest.mark.parametrize("person", [None, openid_connect.Person(id="7", name="Ana")])
def test_the_oldest_session_makes_room_and_an_ended_one_is_forgotten(person, monkeypatch):
    monkeypatch.setattr(sign_in, "MOST", 3)
    sessions = sign_in.Sessions()
    other, _ = sessions.add(None if person else openid_connect.Person(id="1", name=""))
    names = [sessions.add(person)[0] for _ in range(5)]
    assert [bool(sessions.find(name)) for name in names] == [False, False, True, True, True]
    assert sessions.find(other), "the other kind has its own places"
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 9 * 3600)
    sessions.add()
    assert len(sessions) == 1


@pytest.mark.parametrize("name", ["next", "redirect_uri", "back", "return_to"])
def test_nobody_is_sent_to_an_address_that_a_link_names(browser, provider, name):
    evil = {name: "https://evil.example/"}
    there = browser.get(START, params=evil).headers["location"]
    assert "evil" not in there
    go_home(browser.get(f"{provider.approve(there)}&{name}=https://evil.example/"))


def test_another_name_of_this_computer_first_goes_to_the_one_in_the_settings(app, provider):
    """They do not share cookies, so the way back would find nothing."""
    answer = browser_of(app, "http://127.0.0.1:8100").get(START)
    assert answer.headers["location"] == f"http://localhost:8100{START}"
    assert "set-cookie" not in answer.headers and provider.asked == []


def test_when_the_provider_says_no_its_words_are_not_shown(browser, provider, caplog):
    browser.get(START)
    go_home(browser.get(RETURN, params={"error": "access_denied", "error_description": "Call 555-1234"}))
    assert browser.get(ME).json() == {**NOBODY, "problem": openid_connect.STOPPED}
    assert "555" not in caplog.text


UNSAFE = {
    "names another issuer": {"issuer": "http://127.0.0.1:1"},
    "sends the browser over http": {"authorization_endpoint": "http://login.example.com/login"},
    "takes the code over http": {"token_endpoint": "http://login.example.com/token"},
    "has its keys at an http address": {"jwks_uri": "http://login.example.com/keys"},
    "has no keys": {"jwks_uri": None},
    "has a program as address": {"authorization_endpoint": "javascript:alert(1)"},
}


@pytest.mark.parametrize("wrong", UNSAFE)
def test_a_provider_that_is_not_safe_is_not_used(browser, provider, wrong):
    provider.description = UNSAFE[wrong]
    go_home(browser.get(START))
    assert browser.get(ME).json() == {**NOBODY, "problem": openid_connect.UNREADABLE}


def test_keys_in_the_description_itself_do_not_count(browser, provider):
    other = RSAKey.generate_key(2048, {"kid": "one"})
    provider.description = {"jwks": {"keys": [other.as_dict(private=False)]}}
    provider.signed_with = other
    refused(browser, provider)


def test_when_the_provider_is_away_the_portal_goes_on(browser, provider):
    back = provider.approve(browser.get(START).headers["location"])
    provider.stop()
    for address in (START, back):
        go_home(browser.get(address))
        assert browser.get(ME).json() == {**NOBODY, "problem": openid_connect.SILENT}
    catalog = browser.get("/api/catalog").json()
    assert {"kind": "sign_in", "title": "OpenID Connect", "state": "connected"} in catalog["connections"]


def test_another_page_cannot_sign_somebody_out(browser, provider):
    sign_in_with(browser, provider)
    assert browser.post(END, json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert browser.post(END, content="x=1").status_code == 403
    assert browser.get(END).status_code == 405
    assert browser.get(ME).json()["person"]


def test_without_settings_there_is_no_sign_in(repository):
    app = create_app(
        repository, repository / "portal/dist/index.html", ["localhost"], known.connections({}, repository)
    )
    browser = browser_of(app)
    assert browser.get(START).status_code == browser.get(ME).status_code == 404
    assert "sign_in" not in browser.get("/api/catalog").text


LOGIN = "https://login.example.com"
WRONG_SETTINGS = [
    *[({name: ""}, name) for name in settings_of(LOGIN)],
    ({"PORTAL_SIGN_IN_SECRET": "x"}, "unknown setting PORTAL_SIGN_IN_SECRET"),
    ({"PORTAL_SIGN_IN_ISSUER": "http://login.example.com"}, "https"),
    ({"PORTAL_SIGN_IN_ISSUER": "login.example.com"}, "https"),
    ({"PORTAL_SIGN_IN_ADDRESS": "https://portal.example.com"}, "this computer"),
    ({"PORTAL_SIGN_IN_ADDRESS": "http://0.0.0.0:8100"}, "this computer"),
    ({"PORTAL_SIGN_IN_ADDRESS": "localhost:8100"}, "must look like"),
    ({"PORTAL_SIGN_IN_ADDRESS": "http://localhost:8100/portal"}, "must look like"),
    ({"PORTAL_SIGN_IN_ADDRESS": "http://localhost@evil.example"}, "must look like"),
    ({"PORTAL_SIGN_IN_ADDRESS": "http://[::1]:8100"}, "PORTAL_NAMES"),
    ({"PORTAL_NAMES": "127.0.0.1"}, "PORTAL_NAMES"),
]


@pytest.mark.parametrize(("change", "why"), WRONG_SETTINGS)
def test_with_half_or_wrong_settings_it_does_not_start(repository, change, why):
    assert known.connections(settings_of(LOGIN), repository)
    with pytest.raises(ValueError, match=why) as error:
        known.connections(settings_of(LOGIN, **change), repository)
    assert SECRET not in str(error.value)


def test_the_address_is_the_one_that_a_browser_writes():
    assert sign_in._own_address("http://localhost:80/", ["localhost"]) == "http://localhost"
    assert sign_in._own_address("https://[::1]:443", ["::1"]) == "https://[::1]"
