"""The installed console script with a YAML job file (local disk)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import SPARK_OPTIONS, bronze, rows

pytestmark = pytest.mark.integration
# The console script of the venv running the tests (PATH may not include it).
EXE = shutil.which("spark-silver", path=str(Path(sys.executable).parent)) or shutil.which("spark-silver")
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "orders.yaml"


def test_example_job_file(tmp_path):
    lake = tmp_path / "lake"
    bronze(
        lake / "bronze" / "erp" / "orders",
        {
            "NumPedido": ["1", "2", "2", "x"],
            "Cliente": [" Ana ", "Bob", "Bob ", "Eve"],
            "VlrTotal": ["1.234,50", "10,00", "12,00", "1,00"],
            "DtPedido": [
                "19/12/2026 08:30:00",
                "18/12/2026 10:00:00",
                "19/12/2026 10:00:00",
                "01/01/2026 00:00:00",
            ],
            "Pago": ["S", "N", "S", "N"],
        },
    )
    job = tmp_path / "job.yaml"
    job.write_text(EXAMPLE.read_text().replace("/lake/", f"{lake}/"))
    exe = EXE
    assert exe, "install the project (make venv installs it) first"
    proc = subprocess.run([exe, "--job", str(job)], check=False, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["status"] == "ok" and result["rows_quarantined"] == 1
    out = rows(lake / "silver" / "erp" / "orders", ["order_id"])
    assert [(r["order_id"], str(r["amount"]), r["is_paid"]) for r in out] == [
        (1, "1234.50", True),
        (2, "12.00", True),
    ]
    assert "INFO" in proc.stderr and proc.stdout.count("\n") == 1


def test_invalid_job_exit_code(tmp_path):
    exe = EXE
    proc = subprocess.run(
        [exe, "--job-json", '{"version": 1, "source": {}}'], check=False, capture_output=True, text=True
    )
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["status"] == "invalid"
    proc = subprocess.run([exe], check=False, capture_output=True, text=True)
    assert proc.returncode == 2


def test_quality_gate_failure_exit_1(tmp_path):
    lake = tmp_path / "lake"
    bronze(lake / "bronze", {"id": [1, None]})
    job = {
        "version": 1,
        "source": {"path": str(lake / "bronze")},
        "quality": {"rules": [{"type": "not_null", "columns": ["id"]}]},
        "target": {"path": str(lake / "silver")},
        "engine_options": {"spark": SPARK_OPTIONS},
    }
    proc = subprocess.run(
        [EXE, "--job-json", json.dumps(job)], check=False, capture_output=True, text=True, timeout=300
    )
    assert proc.returncode == 1
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["status"] == "failed" and result["rows_in"] == 2
    assert not (lake / "silver").exists()
