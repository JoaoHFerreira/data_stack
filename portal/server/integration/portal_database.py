"""A PostgreSQL for the tests of the portal's own tables. Its passwords are made for one run."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import psycopg

from containers import docker

FOLDER = Path(__file__).resolve().parents[2] / "database"
COMMAND = [sys.executable, "-m", "portal_server.database"]
OWNER, APP = "portal_owner", "portal_app"


class Server:
    """A PostgreSQL in a container, with the database and the users of users.sql."""

    def __init__(self, start_tool) -> None:
        self.passwords = {name: secrets.token_urlsafe() for name in ("postgres", OWNER, APP)}
        self.address = start_tool(
            "postgres:16", 5432, env={"POSTGRES_PASSWORD": self.passwords["postgres"]}, memory="512m"
        )
        self.container = docker("ps", "--quiet", "--filter", f"publish={self.address.split(':')[1]}")
        self._wait()
        docker("cp", str(FOLDER), f"{self.container}:/database")
        self.run("psql --username postgres --file /database/users.sql", "postgres")

    def _wait(self, seconds: int = 60) -> None:
        end = time.monotonic() + seconds
        while True:
            try:
                self.connect("postgres", "postgres").close()
            except psycopg.Error:
                assert time.monotonic() < end, f"PostgreSQL did not start in {seconds} s"
                time.sleep(0.5)
            else:
                return

    def connect(self, user, database="portal"):
        address = f"postgresql://{self.address}/{database}"
        return psycopg.connect(address, user=user, password=self.passwords[user], autocommit=True)

    def run(self, command, user):
        variables = {
            "PGPASSWORD": self.passwords[user],
            "PORTAL_OWNER_PASSWORD": self.passwords[OWNER],
            "PORTAL_DATABASE_PASSWORD": self.passwords[APP],
        }
        options = [part for name, value in variables.items() for part in ("--env", f"{name}={value}")]
        return docker("exec", *options, self.container, "sh", "-c", command)

    def change(self):
        """The command as a person runs it."""
        settings = {
            "PORTAL_DATABASE": f"postgresql://{self.address}/portal",
            "PORTAL_OWNER_PASSWORD": self.passwords[OWNER],
        }
        done = subprocess.run(COMMAND, env=os.environ | settings, capture_output=True, text=True, check=False)
        assert not any(password in done.stdout + done.stderr for password in self.passwords.values())
        return done
