"""A query engine that remembers what it was asked, and a copy of the files that a test can break."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from portal_server.api_checks import read_apis

from data_api.app import create_app

REPOSITORY = Path(__file__).resolve().parents[3]
FOLDERS = (
    "airflow/dags/domains",
    "analytics/apis",
    "analytics/dashboards",
    "analytics/jobs",
    "analytics/metrics",
    "analytics/tables",
    "analytics/tools",
    "docs",
)


class Answer:
    def __init__(self, sql, rows):
        self.sql, self.rows, self.is_running = sql, rows, False

    def advance(self):
        raise AssertionError("it has ended")

    def cancel(self):
        pass


class Engine:
    title = "An engine"

    def __init__(self):
        self.asked = []
        self.rows = []
        self.written = "2026-06-30 02:31:00.123456 UTC"
        self.error = None

    def start(self, sql):
        self.asked.append(sql)
        if self.error:
            raise self.error
        is_time = 'min("_gold_processed_at")' in sql
        return Answer(sql, [[self.written]] if is_time else self.rows)


@pytest.fixture
def engine():
    return Engine()


@pytest.fixture(scope="session")
def apis():
    found, mistakes = read_apis(REPOSITORY, date(2027, 1, 4))
    assert mistakes == []
    return found


@pytest.fixture
def client(apis, engine):
    return TestClient(create_app(apis, engine), base_url="http://localhost")


@pytest.fixture
def real(tmp_path):
    for folder in FOLDERS:
        shutil.copytree(REPOSITORY / folder, tmp_path / folder)
    return tmp_path
