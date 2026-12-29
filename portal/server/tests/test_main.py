"""What the server refuses to start with."""

from __future__ import annotations

import pytest

from portal_server import __main__ as program


@pytest.fixture
def started(monkeypatch, repository):
    """The address on which it would listen."""
    seen = {}
    monkeypatch.setattr(program.uvicorn, "run", lambda app, **options: seen.update(options))
    monkeypatch.setenv("PORTAL_REPOSITORY", str(repository))
    monkeypatch.delenv("PORTAL_HOST", raising=False)
    return seen


def test_it_listens_on_this_computer_only(started, monkeypatch):
    monkeypatch.setenv("PORTAL_GIT", "yes")
    program.main()
    assert started["host"] == "127.0.0.1"


SIGN_IN = {
    "PORTAL_SIGN_IN_ISSUER": "https://login.example.com",
    "PORTAL_SIGN_IN_CLIENT_ID": "portal",
    "PORTAL_SIGN_IN_CLIENT_SECRET": "only-for-this-test",
    "PORTAL_SIGN_IN_ADDRESS": "http://localhost:8100",
}


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "portal.example.com"])
@pytest.mark.parametrize(
    "settings", [{}, {"PORTAL_GIT": "yes"}, {"PORTAL_GITHUB_REPOSITORY": "shop/data"}, SIGN_IN]
)
def test_no_other_computer_reaches_the_portal(started, monkeypatch, host, settings):
    for name, value in {**settings, "PORTAL_HOST": host}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match="PORTAL_HOST"):
        program.main()
    assert started == {}
    monkeypatch.setenv("PORTAL_HOST", "localhost")
    program.main()
    assert started["host"] == "localhost"


def test_with_a_part_of_the_sign_in_it_does_not_start(started, monkeypatch):
    for name, value in SIGN_IN.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("PORTAL_SIGN_IN_CLIENT_SECRET")
    with pytest.raises(ValueError, match="PORTAL_SIGN_IN_CLIENT_SECRET"):
        program.main()
    assert started == {}
