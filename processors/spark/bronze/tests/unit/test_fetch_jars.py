"""scripts/fetch_jars.py: the lock file format (downloads are covered by `make jars`)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pyspark
import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("fetch_jars", ROOT / "scripts" / "fetch_jars.py")
assert spec is not None and spec.loader is not None
fetch_jars = importlib.util.module_from_spec(spec)
sys.modules["fetch_jars"] = fetch_jars  # dataclasses look the module up
spec.loader.exec_module(fetch_jars)


def test_repository_lock_file_is_complete():
    artifacts = fetch_jars.read_lock(ROOT / "jars.lock")
    names = {a.name for a in artifacts}
    assert {"postgresql", "mysql-connector-j", "hadoop-aws", "bundle"} <= names
    assert all(a.sha256 and len(a.sha256) == 64 for a in artifacts)


def test_hadoop_aws_matches_the_hadoop_bundled_with_pyspark():
    jars = Path(pyspark.__file__).parent / "jars"
    bundled = {
        p.name.removeprefix("hadoop-client-api-").removesuffix(".jar")
        for p in jars.glob("hadoop-client-api-*")
    }
    hadoop_aws = next(a for a in fetch_jars.read_lock(ROOT / "jars.lock") if a.name == "hadoop-aws")
    assert bundled == {hadoop_aws.version}


def test_read_lock_and_urls(tmp_path):
    lock = tmp_path / "jars.lock"
    lock.write_text("# comment\n\norg.postgresql:postgresql:42.7.15 abc  # trailing\n", encoding="utf-8")
    (artifact,) = fetch_jars.read_lock(lock)
    assert artifact.file_name == "postgresql-42.7.15.jar"
    assert artifact.sha256 == "abc"
    assert (
        artifact.url("https://repo1.maven.org/maven2")
        == "https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.15/postgresql-42.7.15.jar"
    )


def test_read_lock_rejects_bad_lines(tmp_path):
    lock = tmp_path / "jars.lock"
    lock.write_text("org.postgresql:postgresql\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="expected 'group:artifact:version sha256'"):
        fetch_jars.read_lock(lock)
