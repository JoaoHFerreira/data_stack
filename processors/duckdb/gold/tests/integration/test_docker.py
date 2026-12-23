"""End-to-end with the image (needs Docker): silver-shaped Parquet in, gold out."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from helpers import gold, job, silver, stored

pytestmark = [pytest.mark.integration, pytest.mark.docker]
IMAGE = os.environ.get("GOLD_IMAGE", "duckdb-gold:dev")


@pytest.fixture(scope="module", autouse=True)
def image_available():
    """Skip without the image; with REQUIRE_IMAGE (``make test-image``, as in CI) fail instead."""
    if shutil.which("docker"):
        inspect = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
        if inspect.returncode == 0:
            return
    missing = pytest.fail if os.environ.get("REQUIRE_IMAGE") else pytest.skip
    missing(f"image {IMAGE} not found: run `make image` first")


def _run_image(folder, spec):
    docker = ["docker", "run", "--rm", "--network", "none", "-v", f"{folder}:/data", IMAGE]
    proc = subprocess.run(
        [*docker, "--job-json", spec], capture_output=True, text=True, timeout=300, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_image_end_to_end(tmp_path):
    silver(tmp_path / "silver" / "sales", {"shop": ["a", "a", "b"], "units": [1, 2, 5]})
    for path in [tmp_path, *tmp_path.rglob("*")]:
        path.chmod(0o777)
    spec = job(tmp_path, quality={"results": {"path": str(tmp_path / "quality" / "gold")}})
    result = _run_image(tmp_path, json.dumps(spec).replace(str(tmp_path), "/data"))
    assert result["rows_out"] == 2
    assert gold(tmp_path) == [{"shop": "a", "units": 3}, {"shop": "b", "units": 5}]
    assert [row["rule"] for row in stored(tmp_path / "quality" / "gold")] == ["not_null:shop", "unique:shop"]
