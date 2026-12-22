"""ci/rulesets/*.json: red CI blocks a merge, and a single maintainer is not locked out."""

import json

import yaml
from conftest import CI_DIR, ROOT


def rules(name: str) -> dict[str, dict]:
    ruleset = json.loads((CI_DIR / "rulesets" / f"{name}.json").read_text())
    assert ruleset["enforcement"] == "active"
    return {rule["type"]: rule.get("parameters", {}) for rule in ruleset["rules"]}


def test_main_needs_no_approval():
    # GitHub does not let authors approve their own pull request.
    review = rules("main")["pull_request"]
    assert review["required_approving_review_count"] == 0
    assert review["require_last_push_approval"] is False
    assert review["require_code_owner_review"] is False


def test_main_merge_commits_are_possible():
    main = rules("main")
    assert "merge" in main["pull_request"]["allowed_merge_methods"]
    assert "required_linear_history" not in main


def test_main_cannot_be_deleted_or_force_pushed():
    assert {"deletion", "non_fast_forward"} <= set(rules("main"))


def test_main_requires_the_check_that_ci_reports():
    required = rules("main")["required_status_checks"]["required_status_checks"]
    workflow = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)
    assert [check["context"] for check in required] == [workflow["jobs"]["ci-success"]["name"]]
    # A path filter would leave the required check pending on the pull requests it skips.
    assert not {"paths", "paths-ignore"} & set(workflow["on"]["pull_request"] or {})


def test_release_tags_can_be_created():
    assert "creation" not in rules("release-tags")
