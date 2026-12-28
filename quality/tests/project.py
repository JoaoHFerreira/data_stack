"""Runs dbt on this project, as `make check` does, and reads what it found."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT.parent


@dataclass(frozen=True)
class Answer:
    exit_code: int
    text: str
    folder: Path

    def read(self, name: str) -> dict[str, Any]:
        content: dict[str, Any] = json.loads((self.folder / name).read_text())
        return content

    def found(self) -> dict[str, tuple[str, int | None]]:
        """Per check: its status, and how many rows it found."""
        results = self.read("run_results.json")["results"]
        return {one["unique_id"].split(".")[2]: (one["status"], one["failures"]) for one in results}


def run(command: str, folder: Path, environment: Mapping[str, str]) -> Answer:
    dbt = Path(sys.executable).with_name("dbt")
    options: list[str | Path] = ["--project-dir", PROJECT, "--profiles-dir", PROJECT, "--target-path", folder]
    options += ["--log-path", folder, "--no-use-colors"]
    result = subprocess.run(
        [dbt, command, *options],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": os.environ["PATH"], "HOME": str(folder), **environment},
    )
    return Answer(result.returncode, result.stdout + result.stderr, folder)
