"""The local copy as a code host: only new files, only a new branch, and nothing else moves."""

from __future__ import annotations

import subprocess

import pytest

from portal_server.connectors import AwayError, Change, FileChange, ProposalError, git

MESSAGE = "## What\n\nOne table.\n\nWith a $(touch hacked) `and` 'quotes'."


def run(folder, *arguments):
    who = ("-c", "user.name=Someone", "-c", "user.email=someone@localhost")
    command = ["git", "-C", str(folder), *who, *arguments]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def copy(repository):
    run(repository, "init", "--quiet", "--initial-branch=main")
    run(repository, "add", "--all")
    run(repository, "commit", "--quiet", "--message=Start")
    return repository


@pytest.fixture
def host(copy):
    return git.connect({"PORTAL_GIT": "yes"}, copy)


@pytest.fixture
def change(host, tmp_path_factory):
    def make(name="bring-in-shop-towns", path="airflow/dags/domains/shop/towns.yaml", content="tasks: []\n"):
        folder = tmp_path_factory.mktemp("base")
        files = (FileChange(path=path, content=content),)
        return Change(id=name, title="Bring in towns", body=MESSAGE, files=files, base=host.base(folder))

    return make


def state(copy):
    """Everything that a proposal must leave as it is."""
    return (
        run(copy, "status", "--porcelain"),
        run(copy, "rev-parse", "HEAD"),
        run(copy, "symbolic-ref", "HEAD"),
        run(copy, "diff", "--cached"),
        run(copy, "for-each-ref", "--exclude=refs/heads/portal/", "--format=%(refname) %(objectname)"),
        run(copy, "stash", "list"),
        (copy / ".git/index").read_bytes(),
    )


def test_it_is_off_until_somebody_switches_it_on(copy):
    assert git.connect({}, copy) is None
    assert git.connect({"PORTAL_GIT": "no"}, copy) is None


def test_the_base_is_what_was_committed(copy, host, tmp_path_factory):
    (copy / "airflow/dags/domains/shop/draft.yaml").write_text("not finished")
    folder = tmp_path_factory.mktemp("base")
    assert host.base(folder) == run(copy, "rev-parse", "HEAD")
    assert (folder / "analytics/tables/silver/shop/orders.yaml").exists()
    assert not (folder / "airflow/dags/domains/shop/draft.yaml").exists()
    assert not (folder / ".git").exists()


def test_a_proposal_is_a_new_branch_and_nothing_else_moves(copy, host, change):
    # Somebody is in the middle of something: one file changed, one staged, one new.
    (copy / "docs/business-rules.md").write_text("changed")
    (copy / "staged.txt").write_text("staged")
    run(copy, "add", "staged.txt")
    (copy / "new.txt").write_text("new")
    before = state(copy)

    made = host.propose(change())

    assert state(copy) == before
    assert not (copy / "airflow/dags/domains/shop/towns.yaml").exists()
    assert (made.where, made.state, made.link) == ("portal/bring-in-shop-towns", "waiting", None)
    assert made.files == ("airflow/dags/domains/shop/towns.yaml",)
    assert run(copy, "diff", "--name-status", f"main...{made.where}").split("\n") == [
        "A\tairflow/dags/domains/shop/towns.yaml"
    ]
    assert run(copy, "show", f"{made.where}:{made.files[0]}") == "tasks: []"
    message = run(copy, "log", "-1", "--format=%an|%s|%b", made.where)
    assert message.startswith("Data portal|Bring in towns|## What")
    assert "$(touch hacked) `and` 'quotes'" in message
    assert not list(copy.rglob("hacked"))


def test_it_is_waiting_until_its_files_are_in_main(copy, host, change):
    made = host.propose(change())
    assert host.proposals() == [made]
    # Looked at by a person who checks it out, and improves it.
    run(copy, "checkout", "--quiet", made.where)
    (copy / made.files[0]).write_text("tasks: [better]\n")
    run(copy, "commit", "--quiet", "--all", "--message=Better")
    assert [(item.state, item.title, item.files) for item in host.proposals()] == [
        ("waiting", "Bring in towns", made.files)
    ]
    # Merged as one new commit, as a pull request often is.
    run(copy, "checkout", "--quiet", "main")
    run(copy, "merge", "--quiet", "--squash", made.where)
    run(copy, "commit", "--quiet", "--message=Merged")
    assert [item.state for item in host.proposals()] == ["accepted"]


def test_the_same_twice_is_refused_and_a_deleted_branch_can_be_asked_again(copy, host, change):
    first = host.propose(change())
    tip = run(copy, "rev-parse", first.where)
    with pytest.raises(ProposalError, match="portal/bring-in-shop-towns proposes this already"):
        host.propose(change(content="other"))
    assert run(copy, "rev-parse", first.where) == tip
    run(copy, "branch", "--quiet", "-D", first.where)
    assert host.proposals() == []
    assert host.propose(change(content="other")).state == "waiting"


def test_a_file_that_exists_is_never_changed(copy, host, change):
    with pytest.raises(ProposalError, match="exists already"):
        host.propose(change(path="airflow/dags/domains/shop/_defaults.yaml"))
    assert run(copy, "branch", "--list", "portal/*") == ""


@pytest.mark.parametrize(
    "path", ["/etc/cron.d/x", "../outside", "a/../../b", ".git/hooks/post-commit", "a/.GIT/x"]
)
def test_a_path_outside_the_repository_is_refused(copy, host, change, path):
    with pytest.raises(ProposalError, match="outside the repository"):
        host.propose(change(path=path))
    assert run(copy, "branch", "--list", "portal/*") == ""


def test_a_branch_of_a_person_is_not_a_proposal(copy, host):
    run(copy, "branch", "portal/mine")
    assert host.proposals() == []


def test_a_branch_named_portal_is_in_the_way(copy, host, change):
    run(copy, "branch", "portal")
    with pytest.raises(ProposalError, match="cannot be made"):
        host.propose(change())


def test_it_starts_from_the_branch_that_is_checked_out(copy, host, change):
    run(copy, "checkout", "--quiet", "-b", "work")
    (copy / "more.txt").write_text("more")
    run(copy, "add", "more.txt")
    run(copy, "commit", "--quiet", "--message=More")
    made = host.propose(change())
    assert run(copy, "rev-parse", f"{made.where}^") == run(copy, "rev-parse", "work")
    assert made.files == ("airflow/dags/domains/shop/towns.yaml",)


def test_hooks_and_the_surroundings_have_no_say(copy, host, change, monkeypatch, tmp_path):
    hook = copy / ".git/hooks/reference-transaction"
    hook.write_text(f"#!/bin/sh\ntouch {tmp_path}/hooked\n")
    hook.chmod(0o755)
    monkeypatch.setenv("GIT_DIR", "/nowhere")
    monkeypatch.setenv("GIT_INDEX_FILE", "/nowhere/index")
    made = host.propose(change())
    for name in ("GIT_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name)
    assert run(copy, "rev-parse", "--verify", made.where)
    assert not (tmp_path / "hooked").exists()


def test_no_password_of_the_portal_reaches_git(monkeypatch):
    monkeypatch.setenv("PORTAL_AIRFLOW_PASSWORD", "never")
    assert "never" not in str(git._surroundings())


def test_a_folder_that_is_not_in_git_is_away(repository):
    host = git.connect({"PORTAL_GIT": "yes"}, repository)
    with pytest.raises(AwayError) as error:
        host.proposals()
    assert str(repository) not in str(error.value)
