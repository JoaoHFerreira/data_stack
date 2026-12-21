"""scripts/fetch_jars.py: the lock file format and download retries (real downloads: `make jars`)."""

from __future__ import annotations

import importlib.util
import sys
import urllib.error
from email.message import Message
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


def http_error(code, retry_after=None):
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://repo/x.jar", code, "error", headers, None)


@pytest.fixture
def scripted_download(monkeypatch):
    """Replaces the network: each call raises the next scripted error, then succeeds."""

    def install(*errors):
        pending, sleeps = list(errors), []

        def download(_url, destination):
            if pending:
                raise pending.pop(0)
            destination.write_bytes(b"jar")

        monkeypatch.setattr(fetch_jars, "download", download)
        monkeypatch.setattr(fetch_jars.time, "sleep", sleeps.append)
        return sleeps

    return install


def test_transient_errors_are_retried_with_backoff(scripted_download, tmp_path):
    sleeps = scripted_download(http_error(429), http_error(503), urllib.error.URLError("reset"))
    fetch_jars.download_with_retries("https://repo/x.jar", tmp_path / "x.jar")
    assert (tmp_path / "x.jar").read_bytes() == b"jar"
    assert sleeps == [5, 10, 20]


def test_retry_after_is_honoured_up_to_the_limit(scripted_download, tmp_path):
    sleeps = scripted_download(http_error(429, "7"), http_error(429, "9999"))
    fetch_jars.download_with_retries("https://repo/x.jar", tmp_path / "x.jar")
    assert sleeps == [7, 120]


def test_permanent_errors_are_not_retried(scripted_download, tmp_path):
    sleeps = scripted_download(http_error(404))
    with pytest.raises(urllib.error.HTTPError):
        fetch_jars.download_with_retries("https://repo/x.jar", tmp_path / "x.jar")
    assert sleeps == []


def test_gives_up_after_the_last_attempt(scripted_download, tmp_path):
    sleeps = scripted_download(*[http_error(429)] * fetch_jars.MAX_ATTEMPTS)
    with pytest.raises(urllib.error.HTTPError):
        fetch_jars.download_with_retries("https://repo/x.jar", tmp_path / "x.jar")
    assert len(sleeps) == fetch_jars.MAX_ATTEMPTS - 1
