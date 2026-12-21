import json

import ci_success
import pytest


@pytest.mark.parametrize(
    ("needs", "require", "ok"),
    [
        ({"changes": "success", "component": "success"}, "changes", True),
        ({"changes": "success", "component": "skipped"}, "changes", True),
        ({"changes": "success", "component": "failure"}, "changes", False),
        ({"changes": "success", "component": "cancelled"}, "changes", False),
        ({"changes": "skipped"}, "changes", False),
        ({"component": "success"}, "changes", False),
        ({"changes": "success", "x": "weird"}, "", False),
    ],
)
def test_main(monkeypatch, needs, require, ok):
    monkeypatch.setenv("NEEDS_JSON", json.dumps({k: {"result": v, "outputs": {}} for k, v in needs.items()}))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert ci_success.main(["--require", require]) == (0 if ok else 1)


@pytest.mark.parametrize("raw", ["", "not json", "{}", "[]"])
def test_bad_input(monkeypatch, raw):
    monkeypatch.setenv("NEEDS_JSON", raw)
    assert ci_success.main([]) == 2


def test_summary_written(monkeypatch, tmp_path):
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("NEEDS_JSON", json.dumps({"changes": {"result": "success"}}))
    assert ci_success.main([]) == 0
    assert "| `changes` | success | ok |" in summary.read_text()
