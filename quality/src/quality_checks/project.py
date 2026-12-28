"""Runs dbt on this project and reads what it found."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Answer:
    exit_code: int
    text: str
    folder: Path

    def read(self, name: str) -> dict[str, Any]:
        """A file that dbt wrote. Empty when dbt stopped before it could write it."""
        path = self.folder / name
        content: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
        return content


@dataclass(frozen=True)
class DbtProject:
    folder: Path

    def run(self, command: str, output: Path, environment: Mapping[str, str] = os.environ) -> Answer:
        """All of the project, always: dbt is content with a selection that matches nothing."""
        dbt = Path(sys.executable).with_name("dbt")
        options: list[str | Path] = ["--project-dir", self.folder, "--profiles-dir", self.folder]
        options += ["--target-path", output, "--log-path", output, "--no-use-colors"]
        result = subprocess.run(
            [dbt, command, *options],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            env=dict(environment),
        )
        return Answer(result.returncode, result.stdout, output)
