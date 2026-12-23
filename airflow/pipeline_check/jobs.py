"""Asks the processors whether they would accept a job: their own code decides, no rule is copied here.

Only the module with the rules is imported, so neither Spark nor a database driver is needed. The Rust
programs cannot be asked without compiling them: their jobs are read with the rules of the DuckDB engine,
because a job means the same on every engine (processors/*_JOB_SPEC.md). `engine_options.rust` is the
exception, and is named as not checked.
"""

from __future__ import annotations

import importlib
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pipeline_check.findings import Problem, unknown_name

INVALID_JOB = 2  # the exit code of the job specs, which every processor keeps with its error
Check = Callable[[dict[str, Any]], object]


def _bronze(package: str, module: str) -> Callable[[], Check]:
    return lambda: importlib.import_module(f"{package}.{module}").parse_job


def _silver(package: str) -> Callable[[], Check]:
    def load() -> Check:
        parse_job = importlib.import_module(f"{package}.spec").parse_job
        own = importlib.import_module(f"{package}.engine_options")
        return lambda job: parse_job(job, own.ENGINE, own.OPTIONS)

    return load


# image -> the folder of the code, and where its rules are.
_RULES: dict[str, tuple[str, Callable[[], Check]]] = {
    "duckdb-bronze": ("duckdb/bronze", _bronze("duckdb_bronze", "config")),
    "spark-bronze": ("spark/bronze", _bronze("spark_bronze", "job")),
    "rust-bronze": ("duckdb/bronze", _bronze("duckdb_bronze", "config")),
    "duckdb-silver": ("duckdb/silver", _silver("silver_duckdb")),
    "spark-silver": ("spark/silver", _silver("silver_spark")),
    "rust-silver": ("duckdb/silver", _silver("silver_duckdb")),
    "duckdb-gold": ("duckdb/gold", _bronze("gold_duckdb", "spec")),
}
# The two ways in which the processors say that a name is wrong.
_UNKNOWN_KEYS = re.compile(
    r"(?P<block>.*?):? ?unknown key(?:\(s\) (?P<keys>.+); allowed: (?P<allowed>.+)"
    r"| \(allowed here: (?P<allowed_here>.+)\)| \(did you mean '(?P<near>.+)'\?\)|)"
)
_CHOICE = re.compile(
    r"(?P<place>[^\s:]+):? (?:must be|expected) one of (?P<choices>.+?)[,;] got '(?P<value>.*?)'(?: \(did.*)?"
)


class JobRules:
    """The rules of one processor image."""

    def __init__(self, processors: Path, image: str) -> None:
        folder, load = _RULES[image]
        source = str(processors / folder / "src")
        if source not in sys.path:
            sys.path.insert(0, source)
        self._check = load()

    @staticmethod
    def exist_for(image: str) -> bool:
        return image in _RULES

    def problems(self, job: dict[str, Any]) -> list[Problem]:
        """Most processors stop at their first problem. One that tells them all also says that the right name
        is missing when it is misspelled, so a misspelled name comes alone.
        """
        lines = self._refusal(job)
        wrong_names = [problem for line in lines for problem in _wrong_names(line)]
        return wrong_names or [_readable(line) for line in lines]

    def _refusal(self, job: dict[str, Any]) -> list[str]:
        try:
            self._check(job)
        except Exception as exc:
            if getattr(exc, "exit_code", None) != INVALID_JOB:
                raise
            return getattr(exc, "problems", None) or [str(exc)]
        return []


def forget_aws_settings() -> None:
    """The jobs take them from the cluster, never from the machine that runs the check."""
    for name in [name for name in os.environ if name.startswith("AWS_")]:
        del os.environ[name]


def _wrong_names(line: str) -> list[Problem]:
    match = _UNKNOWN_KEYS.fullmatch(line)
    if not match:
        return []
    block, allowed = match["block"], match["allowed"] or match["allowed_here"] or match["near"]
    keys = (match["keys"] or "").split(", ")
    if not match["keys"]:  # the place ends with the key
        block, _, key = block.rpartition(".")
        keys = [key]
    place = "" if block == "job" else block
    if not allowed:
        return [Problem(f'"{key}" is not known.', place) for key in keys]
    return [unknown_name(place, key, allowed.split(", ")) for key in keys]


def _readable(line: str) -> Problem:
    match = _CHOICE.fullmatch(line)
    if match:
        return unknown_name(match["place"], match["value"], match["choices"].split(", "))
    return Problem(line)
