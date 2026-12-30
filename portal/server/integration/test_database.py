"""The portal's own tables on a real PostgreSQL: each user's rights, the numbered files, a backup read back.

Every person here is invented, and every password is made for one run.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess

import pytest
from psycopg import errors

from conftest import docker
from portal_database import APP, COMMAND, FOLDER, OWNER, Server
from portal_server.database import ChangeError, bring_up_to_date, read_changes

ALL = [change.name for change in read_changes()]
GIVE = """
INSERT INTO portal.role_grant (person_id, role, domain, granted_by) VALUES (%s, %s, %s, %s) RETURNING grant_id
"""
TAKE = "UPDATE portal.role_grant SET taken_by = %s, taken_at = now() WHERE grant_id = %s"


@pytest.fixture(scope="module")
def server(start_tool):
    server = Server(start_tool)
    done = server.change()
    assert (done.returncode, done.stdout) == (0, f"portal-database: {', '.join(ALL)}\n"), done.stderr
    return server


@pytest.fixture
def app(server):
    with server.connect(APP) as connection:
        yield connection


@pytest.fixture
def owner(server):
    with server.connect(OWNER) as connection:
        yield connection


def one(connection, sql, *values):
    (found,) = connection.execute(sql, values).fetchone()
    return found


def person(app, name="Ana Example"):
    sql = "INSERT INTO portal.person (subject, name) VALUES (%s, %s) RETURNING person_id"
    return one(app, sql, secrets.token_hex(), name)


def test_the_same_role_is_open_only_once_and_can_be_given_again_after_it_ended(app):
    ana, admin = person(app), person(app)
    first = one(app, GIVE, ana, "reader", "commerce", admin)
    one(app, GIVE, ana, "reader", "*", admin)
    one(app, GIVE, ana, "builder", "commerce", admin)
    with pytest.raises(errors.UniqueViolation):
        app.execute(GIVE, (ana, "reader", "commerce", admin))
    app.execute(TAKE, (admin, first))
    assert one(app, GIVE, ana, "reader", "commerce", admin) != first


@pytest.mark.parametrize("user", [APP, OWNER])
def test_an_ended_role_never_changes_whoever_asks(server, app, user):
    admin = person(app)
    ended = one(app, GIVE, person(app), "admin", "*", admin)
    app.execute(TAKE, (admin, ended))
    with server.connect(user) as connection:
        for change in ("taken_at = NULL, taken_by = NULL", "taken_at = now()", f"taken_by = {admin}"):
            with pytest.raises(errors.RaiseException, match="has ended and cannot change"):
                connection.execute(f"UPDATE portal.role_grant SET {change} WHERE grant_id = %s", (ended,))


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM portal.role_grant",
        "DELETE FROM portal.person",
        "TRUNCATE portal.role_grant",
        "UPDATE portal.role_grant SET role = 'admin'",
        "UPDATE portal.role_grant SET person_id = 1",
        "UPDATE portal.role_grant SET granted_by = NULL",
        "UPDATE portal.person SET subject = 'x'",
        "UPDATE portal.person SET first_seen = now()",
        "INSERT INTO portal.role_grant (person_id, role, granted_at) VALUES (1, 'admin', '2020-01-01')",
        "INSERT INTO portal.role_grant (person_id, role, taken_by, taken_at) VALUES (1, 'admin', 1, now())",
        "ALTER TABLE portal.role_grant DISABLE TRIGGER keep_ended_roles",
        "ALTER TABLE portal.person ADD COLUMN mail text",
        "DROP TABLE portal.role_grant",
        "CREATE TABLE portal.other (a int)",
        "CREATE TABLE public.other (a int)",
        "CREATE TEMPORARY TABLE other (a int)",
        "CREATE SCHEMA other",
        "DELETE FROM portal.schema_change",
        "SET ROLE portal_owner",
        "SET session_replication_role = replica",
    ],
)
def test_the_user_of_the_server_can_delete_nothing_and_change_no_table(app, statement):
    with pytest.raises(errors.InsufficientPrivilege):
        app.execute(statement)


def test_the_user_of_the_server_can_do_its_work(app):
    ana = person(app)
    app.execute("UPDATE portal.person SET name = 'Ana New', left_at = now() WHERE person_id = %s", (ana,))
    assert one(app, "SELECT name FROM portal.person WHERE person_id = %s", ana) == "Ana New"


@pytest.mark.parametrize(
    ("role", "domain", "values"),
    [
        ("owner", "*", ""),
        ("reader", "", ""),
        ("reader", "*", ", taken_at = now()"),
        ("reader", "*", None),
        ("admin", "commerce", ""),
    ],
)
def test_what_makes_no_sense_is_refused(owner, app, role, domain, values):
    ana = person(app)
    with pytest.raises(errors.CheckViolation), owner.transaction():
        given = one(owner, GIVE, ana, role, domain, None)
        ended = "taken_by = 1, taken_at = '2020-01-01'" if values is None else f"granted_by = NULL{values}"
        owner.execute(f"UPDATE portal.role_grant SET {ended} WHERE grant_id = {given}")


@pytest.mark.parametrize("values", [("", "Ana"), ("x", "")])
def test_a_person_has_an_id_and_a_name(app, values):
    with pytest.raises(errors.CheckViolation):
        app.execute("INSERT INTO portal.person (subject, name) VALUES (%s, %s)", values)


def test_a_file_runs_once(server):
    done = server.change()
    assert (done.returncode, done.stdout) == (0, "portal-database: nothing to do\n")


def changes(folder, *texts):
    """The files of the repository, and these after them."""
    for number, text in enumerate(texts, len(ALL) + 1):
        (folder / f"{number:04}_new.sql").write_text(text)
    for name in ALL:
        (folder / name).write_text((FOLDER / "changes" / name).read_text())
    return read_changes(folder)


def tables(connection):
    found = connection.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'portal'")
    return {name for (name,) in found}


@pytest.fixture
def other(start_tool):
    """A server of its own, for a test that changes the tables."""
    return Server(start_tool)


def test_a_file_that_fails_halfway_leaves_nothing_behind_and_the_ones_before_it_stay(other, tmp_path):
    before = {"schema_change", "person", "role_grant"}
    broken = "CREATE TABLE portal.half (a int); INSERT INTO portal.half VALUES (1); SELECT 1 / 0;"
    with other.connect(OWNER) as owner:
        with pytest.raises(errors.DivisionByZero):
            bring_up_to_date(owner, changes(tmp_path, "CREATE TABLE portal.more (a int);", broken))
        assert tables(owner) == before | {"more"}
        repaired = changes(tmp_path, "CREATE TABLE portal.more (a int);", broken.replace("1 / 0", "1"))
        assert bring_up_to_date(owner, repaired) == [repaired[-1].name]
        assert tables(owner) == before | {"more", "half"}
        for wrong in (repaired[: len(ALL)], changes(tmp_path, "SELECT 1;")):
            with pytest.raises(ChangeError, match="was changed or is gone"):
                bring_up_to_date(owner, wrong)


def test_two_programs_at_the_same_time_run_each_file_once(other):
    settings = {
        "PORTAL_DATABASE": f"postgresql://{other.address}/portal",
        "PORTAL_OWNER_PASSWORD": other.passwords[OWNER],
    }
    running = [
        subprocess.Popen(COMMAND, env=os.environ | settings, stdout=subprocess.PIPE, text=True)
        for _ in range(3)
    ]
    said = sorted(each.communicate(timeout=60)[0] for each in running)
    nothing = "portal-database: nothing to do\n"
    assert said == [f"portal-database: {', '.join(ALL)}\n", nothing, nothing]


ROWS = {
    "person": "SELECT * FROM portal.person ORDER BY person_id",
    "role_grant": "SELECT * FROM portal.role_grant ORDER BY grant_id",
    "schema_change": "SELECT * FROM portal.schema_change ORDER BY name",
}
RIGHTS = """
SELECT table_name, column_name, grantee, privilege_type FROM information_schema.column_privileges
WHERE table_schema = 'portal' ORDER BY 1, 2, 3, 4
"""


def content(server):
    with server.connect(OWNER) as owner:
        return {name: owner.execute(sql).fetchall() for name, sql in (ROWS | {"rights": RIGHTS}).items()}


def test_a_backup_brings_back_every_row_and_the_rights_of_both_users(server, app, other, tmp_path):
    admin, gone = person(app, "Zoë O'Example"), person(app)
    one(app, GIVE, admin, "admin", "*", None)
    app.execute(TAKE, (admin, one(app, GIVE, gone, "builder", "commerce", admin)))
    app.execute("UPDATE portal.person SET left_at = now() WHERE person_id = %s", (gone,))

    server.run("/database/backup.sh /tmp/portal.backup", OWNER)
    assert server.run("stat -c %a /tmp/portal.backup", OWNER) == "600"
    docker("cp", f"{server.container}:/tmp/portal.backup", str(tmp_path / "portal.backup"))
    docker("cp", str(tmp_path / "portal.backup"), f"{other.container}:/tmp/portal.backup")
    other.run("/database/restore.sh /tmp/portal.backup", OWNER)

    before = content(server)
    assert content(other) == before
    assert min(len(before[name]) for name in (*ROWS, "rights")) > 0
    assert other.change().stdout == "portal-database: nothing to do\n"
    with other.connect(APP) as copy:
        ended = one(copy, "SELECT grant_id FROM portal.role_grant WHERE person_id = %s", gone)
        with pytest.raises(errors.RaiseException, match="has ended"):
            copy.execute(TAKE, (admin, ended))
        with pytest.raises(errors.InsufficientPrivilege):
            copy.execute("DELETE FROM portal.person")
        # The next number follows the ones of the backup.
        assert person(copy) > gone

    with pytest.raises(AssertionError, match="already exists"):
        other.run("/database/restore.sh /tmp/portal.backup", OWNER)
    with pytest.raises(AssertionError, match="is there already"):
        server.run("/database/backup.sh /tmp/portal.backup", OWNER)


def test_the_lines_of_the_runbook_work_as_a_person_copies_them(server, app):
    left, undone = re.findall(r"```sql\n(UPDATE .*?)```", (FOLDER / "README.md").read_text(), re.S)
    admin = person(app)
    given = one(app, GIVE, admin, "admin", "*", None)
    app.execute(TAKE, (admin, given))
    for sql, expected in ((left, True), (undone, False)):
        assert "= 1;" in sql
        with server.connect(OWNER) as owner:
            owner.execute(sql.replace("= 1;", f"= {admin};"))
        question = "SELECT left_at IS NOT NULL FROM portal.person WHERE person_id = %s"
        assert one(app, question, admin) is expected
    assert one(app, "SELECT taken_at IS NOT NULL FROM portal.role_grant WHERE grant_id = %s", given)
