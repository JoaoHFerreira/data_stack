import os
import stat
import sys
from pathlib import Path

import pytest

CI_DIR = Path(__file__).resolve().parent.parent
ROOT = CI_DIR.parent
SCRIPTS = CI_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))


def pytest_configure(config):
    config.addinivalue_line("markers", "docker: needs a Docker daemon (make test-integration)")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("CI_TEST_DOCKER") == "1":
        return
    skip = pytest.mark.skip(reason="set CI_TEST_DOCKER=1 (make test-integration)")
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def fake_bin(tmp_path):
    """A PATH dir for fake executables that log their argv to calls.log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"

    def add(name: str, body: str = "") -> Path:
        path = bin_dir / name
        path.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{log}"\n{body}\n')
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return path

    add.dir = bin_dir
    add.log = log
    add.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    return add
