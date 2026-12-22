"""The helper itself: a container is started, answers, and is limited to this computer."""

from __future__ import annotations

import urllib.request


def test_a_tool_is_started_on_this_computer_only(start_tool):
    address = start_tool("python:3.12-slim", 8000, "python", "-m", "http.server", ready="/", memory="128m")
    assert address.startswith("127.0.0.1:")
    with urllib.request.urlopen(f"http://{address}/", timeout=5) as answer:
        assert answer.status == 200
