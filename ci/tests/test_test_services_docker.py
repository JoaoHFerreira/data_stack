"""Real Docker run of ci/scripts/test-services.sh on spare ports (make test-integration)."""

import os
import subprocess

import pytest
from conftest import SCRIPTS

pytestmark = pytest.mark.docker


def test_services_up_verify_down():
    env = {
        **os.environ,
        "TEST_PG_PORT": "25432",
        "TEST_MYSQL_PORT": "23306",
        "TEST_S3_PORT": "25000",
        "TEST_SERVICES_PROJECT": "ci-selftest",
    }
    script = str(SCRIPTS / "test-services.sh")
    try:
        up = subprocess.run([script, "up"], env=env, capture_output=True, text=True, timeout=400, check=False)
        assert up.returncode == 0, up.stderr
        assert "TEST_S3_ENDPOINT=http://127.0.0.1:25000" in up.stdout
        dbs = subprocess.run(
            [
                "docker",
                "exec",
                "ci-selftest-mysql-1",
                "mysql",
                "-utest",
                "-ptest",
                "-h127.0.0.1",
                "-e",
                "CREATE DATABASE ci_selftest; DROP DATABASE ci_selftest;",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert dbs.returncode == 0, dbs.stderr
        slot = subprocess.run(
            [
                "docker",
                "exec",
                "ci-selftest-postgres-1",
                "psql",
                "postgresql://test:test@127.0.0.1/test",
                "-tAc",
                "SELECT pg_drop_replication_slot(slot_name) FROM "
                "(SELECT (pg_create_logical_replication_slot('ci_selftest', 'pgoutput')).slot_name) s",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert slot.returncode == 0, slot.stderr
    finally:
        subprocess.run([script, "down"], env=env, capture_output=True, check=False)
