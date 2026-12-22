"""End-to-end with the image (needs Docker): silver-shaped Parquet in, gold out."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from helpers import gold, job, silver

pytestmark = [pytest.mark.integration, pytest.mark.docker]
IMAGE = os.environ.get("GOLD_IMAGE", "duckdb-gold:dev")


def _image_available():
    if not shutil.which("docker"):
        return False
    inspect = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
    return inspect.returncode == 0


def _run_image(folder, spec):
    docker = ["docker", "run", "--rm", "--network", "none", "-v", f"{folder}:/data", IMAGE]
    proc = subprocess.run(
        [*docker, "--job-json", spec], capture_output=True, text=True, timeout=300, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not _image_available(), reason=f"image {IMAGE} not built (make image)")
def test_image_end_to_end(tmp_path):
    silver(tmp_path / "silver" / "sales", {"shop": ["a", "a", "b"], "units": [1, 2, 5]})
    for path in [tmp_path, *tmp_path.rglob("*")]:
        path.chmod(0o777)
    result = _run_image(tmp_path, json.dumps(job(tmp_path)).replace(str(tmp_path), "/data"))
    assert result["rows_out"] == 2
    assert gold(tmp_path) == [{"shop": "a", "units": 3}, {"shop": "b", "units": 5}]
