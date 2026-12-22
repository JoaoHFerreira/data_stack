"""The record ``run_log`` keeps of one run (SILVER_JOB_SPEC.md, "Run log"): the job and its result.

This module is engine-neutral, like ``results.py``: it builds the name and the bytes, and the
engine's own storage writes them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

# The error text of any other outcome comes from an engine or a library, and can quote a row.
RECORDED_STATUSES = ("ok", "failed")


def record_file(job: Mapping[str, Any], result: Mapping[str, Any]) -> tuple[str, bytes]:
    """(file name, JSON bytes). The names of the files stay out: a hive partition folder holds a
    value of a row, and records are kept."""
    line = {key: value for key, value in result.items() if key != "files"}
    if isinstance(line.get("quarantine"), dict):
        line["quarantine"] = {key: value for key, value in line["quarantine"].items() if key != "files"}
    text = json.dumps({"job": job, "result": line}, ensure_ascii=False, default=str)
    return f"{result['run_id']}.json", text.encode()
