"""Shared pytest setup: make ``src`` importable when pytest runs from another directory."""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:  # pytest started from another project's venv (e.g. `pytest` at the repo root)
    import pyspark  # noqa: F401
except ImportError:
    collect_ignore_glob = ["*"]
