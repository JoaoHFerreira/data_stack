"""GitHub as a code host: only a new branch and a new pull request, and the key goes nowhere else."""

from __future__ import annotations

import pytest

from fake_github import KEY, NAME, FakeGitHub, serve
from portal_server.connectors import AwayError, Change, FileChange, ProposalError, github
from test_git import run

BODY = (
    "## What\n\nOne table.\n\n## Why\n\nWith a $(touch hacked) `and` 'quotes'.\n\n## Reference docs\n\n- one"
)
TOWNS = "airflow/dags/domains/shop/towns.yaml"


@pytest.fixture
def fake(repository):
    run(repository, "init", "--quiet", "--initial-branch=main")
    run(repository, "add", "--all")
    run(repository, "commit", "--quiet", "--message=Start")
    fake = FakeGitHub(repository)
    server = serve(fake)
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def connected(fake, tmp_path):
    def connect(**more):
        settings = {"REPOSITORY": NAME, "TOKEN": KEY, "API": fake.address, **more}
        return github.connect({f"PORTAL_GITHUB_{name}": value for name, value in settings.items()}, tmp_path)

    return connect


@pytest.fixture
def host(connected):
    return connected()


@pytest.fixture
def change(host, tmp_path_factory):
    def make(name="bring-in-shop-towns", path=TOWNS, content="tasks: []\n# São Paulo\n"):
        base = host.base(tmp_path_factory.mktemp("base"))
        files = (FileChange(path=path, content=content),)
        return Change(id=name, title="Bring in towns", body=BODY, files=files, base=base)

    return make


def branches(fake):
    return fake.git("for-each-ref", "--format=%(refname:short)", "refs/heads").split()


def written(fake):
    return [question for question in fake.asked if question[0] != "GET"]


def test_the_base_is_the_main_branch_and_its_address_gets_no_key(fake, host, tmp_path):
    """fake_github.py refuses to give the files to somebody who shows the key."""
    folder = tmp_path / "base"
    folder.mkdir()
    assert host.base(folder) == fake.git("rev-parse", "main")
    assert (folder / "analytics/tables/silver/shop/orders.yaml").exists()
    assert not (folder / ".git").exists()


def test_a_proposal_is_a_new_branch_and_a_pull_request(fake, host, change):
    before = fake.git("rev-parse", "main")
    made = host.propose(change())

    assert fake.git("rev-parse", "main") == before
    assert branches(fake) == ["main", "portal/bring-in-shop-towns"]
    assert (made.id, made.where, made.state) == (
        "bring-in-shop-towns",
        "portal/bring-in-shop-towns",
        "waiting",
    )
    assert (made.files, made.link) == ((TOWNS,), "https://github.example/shop/data/pull/1")
    assert fake.git("diff", "--name-status", f"main...{made.where}") == f"A\t{TOWNS}"
    assert fake.git("show", f"{made.where}:{TOWNS}") == "tasks: []\n# São Paulo"
    assert fake.git("log", "-1", "--format=%P", made.where) == before
    assert "$(touch hacked) `and` 'quotes'" in fake.git("log", "-1", "--format=%B", made.where)
    (pull,) = fake.pulls
    assert pull["title"] == "Bring in towns" and pull["body"].startswith(BODY)
    # And nothing more: no merge, no approval, no change of something that was there.
    assert [path.removeprefix(f"/repos/{NAME}") for _, path in written(fake)] == [
        "/git/trees",
        "/git/commits",
        "/git/refs",
        "/pulls",
    ]
    assert host.proposals() == [made]


def test_it_is_accepted_when_it_was_merged_and_refused_when_it_was_closed(fake, host, change):
    first = host.propose(change("one", "one.yaml"))
    second = host.propose(change("two", "two.yaml"))
    third = host.propose(change("three", "three.yaml"))
    fake.merge(1)
    fake.pulls[1]["state"] = "closed"
    assert [(item.id, item.state, item.files) for item in host.proposals()] == [
        ("three", "waiting", third.files),
        ("two", "refused", second.files),
        ("one", "accepted", first.files),
    ]


DONE = "completed"


@pytest.mark.parametrize(
    ("runs", "checks"),
    [
        ([], None),
        ([("queued",)], "running"),
        ([(DONE, "success"), ("in_progress", None, 2)], "running"),
        ([(DONE, "success"), (DONE, "skipped", 2)], "passed"),
        ([(DONE, "success"), (DONE, "failure", 2)], "failed"),
        # Known before the others are done.
        ([(DONE, "timed_out"), ("in_progress", None, 2)], "failed"),
        # Started again: only the last run of a workflow counts.
        ([(DONE, "cancelled"), (DONE, "success")], "passed"),
        ([(DONE, "success"), (DONE, "action_required")], "failed"),
    ],
)
def test_what_the_checks_say(fake, host, change, runs, checks):
    host.propose(change())
    for run_ in runs:
        fake.add_run(1, *run_)
    assert [item.checks for item in host.proposals()] == [checks]


def test_the_checks_of_a_closed_request_are_not_asked(fake, host, change):
    host.propose(change())
    fake.add_run(1, DONE, "failure")
    fake.merge(1)
    fake.asked.clear()
    assert [(item.state, item.checks) for item in host.proposals()] == [("accepted", None)]
    assert not [path for _, path in fake.asked if path.endswith("/runs")]


def test_a_key_that_may_not_see_the_checks_still_lists_the_requests(fake, host, change):
    made = host.propose(change())
    fake.broken[("GET", "/actions/runs")] = 403
    assert host.proposals() == [made]


def test_only_the_pull_requests_of_the_portal_are_listed(fake, host, change):
    made = host.propose(change())
    commit = fake.git("rev-parse", made.where)
    mark = fake.pulls[0]["body"]
    fake.add_pull("claude/something", commit, body=mark)
    fake.add_pull(made.where, commit, body=None)
    # Everybody can copy the repository and give a branch every name.
    fake.add_pull(made.where, commit, body=mark, repo="somebody/data")
    fake.add_pull(made.where, commit, body=mark, repo=None)
    assert host.proposals() == [made]


def test_the_files_of_a_commit_are_asked_once(fake, host, change):
    host.propose(change())
    host.proposals()
    fake.asked.clear()
    host.proposals()
    assert not [path for _, path in fake.asked if path.endswith("/files")]


def test_the_same_twice_is_refused_and_a_deleted_branch_can_be_asked_again(fake, host, change):
    first = host.propose(change())
    tip = fake.git("rev-parse", first.where)
    fake.asked.clear()
    with pytest.raises(ProposalError, match="portal/bring-in-shop-towns proposes this already"):
        host.propose(change(content="other"))
    assert fake.git("rev-parse", first.where) == tip and not written(fake)
    fake.remove_ref(first.where)
    assert host.propose(change(content="other")).state == "waiting"


def test_a_file_that_exists_is_never_changed(fake, host, change):
    with pytest.raises(ProposalError, match="exists already"):
        host.propose(change(path="airflow/dags/domains/shop/_defaults.yaml"))
    assert branches(fake) == ["main"] and not written(fake)


@pytest.mark.parametrize("path", ["/etc/cron.d/x", "a/../../b", ".git/hooks/post-commit"])
def test_a_path_outside_the_repository_is_refused(fake, host, change, path):
    with pytest.raises(ProposalError, match="outside"):
        host.propose(change(path=path))
    assert not written(fake)


@pytest.mark.parametrize("code", [0, 403, 422, 500])
@pytest.mark.parametrize("step", ["/git/refs", "/pulls"])
def test_nothing_is_left_when_a_step_fails(fake, host, change, step, code):
    """0: GitHub did it, and its answer got lost."""
    wanted = change()
    fake.broken[("POST", step)] = code
    with pytest.raises((AwayError, ProposalError)):
        host.propose(wanted)
    assert branches(fake) == ["main"]
    assert all(pull["state"] == "closed" for pull in fake.pulls)
    fake.broken.clear()
    assert host.propose(wanted).state == "waiting"


def test_a_branch_of_somebody_else_is_not_removed(fake, host, change, monkeypatch):
    """Made between our look and our own branch."""
    wanted = change()
    fake.git("branch", f"portal/{wanted.id}", "main")
    find = host._find
    looked = iter([None])
    monkeypatch.setattr(host, "_find", lambda path: next(looked, None) if "ref/heads" in path else find(path))
    with pytest.raises(ProposalError, match="proposes this already"):
        host.propose(wanted)
    monkeypatch.undo()
    host._take_back(f"portal/{wanted.id}", "another commit")
    assert branches(fake) == ["main", f"portal/{wanted.id}"]


@pytest.mark.parametrize(
    ("more", "said"),
    [
        ({"TOKEN": ""}, "The portal has no key for GitHub."),
        ({"TOKEN": "wrong"}, "GitHub refuses the key of the portal."),
        ({"REPOSITORY": "shop/other"}, "does not know this repository"),
    ],
)
def test_the_reason_is_said_without_the_key(connected, caplog, more, said):
    with pytest.raises(AwayError, match=said) as error:
        connected(**more).proposals()
    assert KEY not in str(error.value) + caplog.text


@pytest.mark.parametrize(("code", "said"), [(429, "used too often"), (502, "answers with an error")])
def test_an_error_of_github_is_said(fake, host, code, said):
    fake.broken[("GET", "/pulls")] = code
    with pytest.raises(AwayError, match=said):
        host.proposals()


@pytest.mark.parametrize(
    "more",
    [
        {"REPOSITORY": "https://github.com/shop/data"},
        {"REPOSITORY": "shop/data/../../user"},
        {"API": "http://github.example"},
        {"API": "https://user:word@github.example"},
    ],
)
def test_a_wrong_setting_stops_the_start(connected, more):
    with pytest.raises(ValueError, match="PORTAL_GITHUB_REPOSITORY"):
        connected(**more)


def test_a_link_is_a_web_address(fake, host, change):
    host.propose(change())
    fake.pulls[0]["html_url"] = "javascript:alert(1)"
    assert host.proposals()[0].link is None
