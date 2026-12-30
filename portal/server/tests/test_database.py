"""The numbered files of portal/database/changes. integration/test_database.py runs them on a PostgreSQL."""

from __future__ import annotations

import pytest

from portal_server.database import ChangeError, connect, read_changes


def test_the_files_of_the_repository_are_in_order():
    first, *_ = read_changes()
    assert first.name == "0001_people_and_roles.sql"


@pytest.mark.parametrize(
    "names", [["0002_a.sql"], ["0001_a.sql", "0003_b.sql"], ["1_a.sql"], ["0001_a.txt"], []]
)
def test_a_gap_or_another_name_is_refused(tmp_path, names):
    for name in names:
        (tmp_path / name).write_text("SELECT 1;")
    with pytest.raises(ChangeError):
        read_changes(tmp_path)


@pytest.mark.parametrize("line", ["COMMIT;", "begin;", "  ROLLBACK TO a;", "START TRANSACTION;", "END;"])
def test_a_file_cannot_end_the_whole_of_it(tmp_path, line):
    (tmp_path / "0001_a.sql").write_text(f"SELECT 1;\n{line}\nSELECT 2;")
    with pytest.raises(ChangeError, match="as a whole or not at all"):
        read_changes(tmp_path)


@pytest.mark.parametrize("missing", ["PORTAL_DATABASE", "PORTAL_OWNER_PASSWORD"])
def test_both_settings_are_needed(missing):
    settings = {"PORTAL_DATABASE": "postgresql://localhost:1/portal", "PORTAL_OWNER_PASSWORD": "x"}
    del settings[missing]
    with pytest.raises(ChangeError, match="are needed"):
        connect(settings)
