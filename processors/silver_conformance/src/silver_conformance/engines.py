"""How to start each silver engine: a local command (venv entry point / cargo binary) or its image.

Local (default, `CONFORMANCE_RUNNER=local`), first match wins:

- duckdb: `$DUCKDB_SILVER_CMD`, `processors/duckdb/silver/.venv/bin/duckdb-silver`, `duckdb-silver` on PATH
- spark: `$SPARK_SILVER_CMD`, `processors/spark/silver/.venv/bin/spark-silver`, `spark-silver` on PATH
- rust: `$RUST_SILVER_CMD`, `$CARGO_TARGET_DIR/{release,debug}/rust-silver`,
  `processors/rust/silver/target/{release,debug}/rust-silver`, `rust-silver` on PATH

Docker (`CONFORMANCE_RUNNER=docker`): `docker run --rm` of `<engine>-silver:$IMAGE_TAG`
(`$IMAGE_REGISTRY/` prefix when set; `$DUCKDB_SILVER_IMAGE` etc. override), with the case's
temporary lake mounted at the same path so job paths are identical.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

ENGINES = ("duckdb", "spark", "rust")
HERE = os.path.dirname(os.path.abspath(__file__))
PROCESSORS = os.path.normpath(os.path.join(HERE, "..", "..", ".."))

# Tuning so that every job also runs on a small machine; each engine ignores the others' entries.
ENGINE_OPTIONS: dict[str, Any] = {"spark": {"cores": 2, "driver_memory": "1g", "shuffle_partitions": 4}}


@dataclass(frozen=True)
class Engine:
    name: str
    argv: tuple[str, ...]  # command before `--job-json`
    docker: bool = False

    def run(self, job: dict[str, Any], mount: str, timeout: float = 900) -> tuple[int, dict[str, Any], str]:
        """Run one job; return (exit code, parsed last stdout line, stderr)."""
        payload = json.dumps(job)
        argv = list(self.argv)
        if self.docker:
            uid = f"{os.getuid()}:{os.getgid()}"
            image = argv.pop()
            argv += ["--user", uid, "-e", "HOME=/tmp", "-v", f"{mount}:{mount}", image]
        p = subprocess.run([*argv, "--job-json", payload], capture_output=True, text=True, timeout=timeout)
        lines = [ln for ln in p.stdout.strip().splitlines() if ln.strip()]
        try:
            res = json.loads(lines[-1]) if lines else {}
        except json.JSONDecodeError:
            res = {"status": "unparsable", "stdout_tail": lines[-1][:200]}
        if not isinstance(res, dict):
            res = {"status": "unparsable"}
        return p.returncode, res, p.stderr


def _first_executable(cands: list[str]) -> str | None:
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def _local(name: str) -> tuple[tuple[str, ...] | None, str]:
    env = os.environ.get(f"{name.upper()}_SILVER_CMD")
    if env:
        argv = tuple(shlex.split(env))
        if argv and (shutil.which(argv[0]) or os.access(argv[0], os.X_OK)):
            return argv, ""
        return None, f"{name.upper()}_SILVER_CMD={env!r} is not executable"
    exe = f"{name}-silver"
    cands = [os.path.join(PROCESSORS, name, "silver", ".venv", "bin", exe)]
    if name == "rust":
        tdirs = [os.environ.get("CARGO_TARGET_DIR", ""), os.path.join(PROCESSORS, "rust", "silver", "target")]
        cands = [os.path.join(t, prof, exe) for t in tdirs if t for prof in ("release", "debug")]
    found = _first_executable(cands) or shutil.which(exe)
    if found:
        return (found,), ""
    hint = {
        "duckdb": "set DUCKDB_SILVER_CMD or `uv sync` in processors/duckdb/silver",
        "spark": "set SPARK_SILVER_CMD or `make venv` in processors/spark/silver (needs a JRE 17+)",
        "rust": "set RUST_SILVER_CMD or CARGO_TARGET_DIR, or `cargo build` in processors/rust/silver",
    }[name]
    return None, f"{name} engine not found ({hint})"


def _docker(name: str) -> tuple[tuple[str, ...] | None, str]:
    image = os.environ.get(f"{name.upper()}_SILVER_IMAGE")
    if not image:
        reg = os.environ.get("IMAGE_REGISTRY", "")
        image = f"{reg + '/' if reg else ''}{name}-silver:{os.environ.get('IMAGE_TAG', 'dev')}"
    if not shutil.which("docker"):
        return None, "docker not installed"
    p = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
    if p.returncode != 0:
        why = "docker daemon not reachable" if "daemon" in p.stderr else f"image {image} not found (make image)"
        return None, f"{name}: {why}"
    return ("docker", "run", "--rm", image), ""


def resolve(name: str, runner: str | None = None) -> tuple[Engine | None, str]:
    """The engine, or None and the reason it is missing (the test is then skipped)."""
    runner = runner or os.environ.get("CONFORMANCE_RUNNER", "local")
    if name not in ENGINES:
        return None, f"unknown engine {name!r} (expected one of {', '.join(ENGINES)})"
    if runner == "docker":
        argv, why = _docker(name)
        return (Engine(name, argv, docker=True) if argv else None), why
    if runner != "local":
        return None, f"CONFORMANCE_RUNNER must be local or docker, not {runner!r}"
    argv, why = _local(name)
    return (Engine(name, argv) if argv else None), why


def selected() -> list[str]:
    raw = os.environ.get("ENGINES", "") or ",".join(ENGINES)
    return [e.strip() for e in raw.replace(" ", ",").split(",") if e.strip()]
