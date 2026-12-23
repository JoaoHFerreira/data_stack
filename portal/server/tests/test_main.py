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


def test_a_portal_that_others_can_reach_makes_no_branch(started, monkeypatch):
    monkeypatch.setenv("PORTAL_HOST", "0.0.0.0")
    program.main()
    assert started.pop("host") == "0.0.0.0"
    monkeypatch.setenv("PORTAL_GIT", "yes")
    with pytest.raises(SystemExit, match="PORTAL_GIT"):
        program.main()
    assert "host" not in started
