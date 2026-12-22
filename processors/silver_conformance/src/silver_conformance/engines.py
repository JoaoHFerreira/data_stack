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
    argv: tuple[str, ...]
    docker: bool = False

    def run(self, job: dict[str, Any], mount: str, timeout: float = 900) -> tuple[int, dict[str, Any], str]:
        """Run one job; return (exit code, parsed last stdout line, stderr)."""
        command = [*self.command(mount), "--job-json", json.dumps(job)]
        # A failing job is a result to compare (exit code + result line), not an error.
        process = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        return process.returncode, parse_result_line(process.stdout), process.stderr

    def command(self, mount: str) -> list[str]:
        """The command line before `--job-json`; for docker, the lake is mounted at the same path."""
        if not self.docker:
            return list(self.argv)
        *docker_run, image = self.argv
        user = f"{os.getuid()}:{os.getgid()}"
        return [*docker_run, "--user", user, "-e", "HOME=/tmp", "-v", f"{mount}:{mount}", image]


def parse_result_line(stdout: str) -> dict[str, Any]:
    """The last non-empty stdout line as JSON (spec: result line), or a status `unparsable`."""
    lines = [ln for ln in stdout.strip().splitlines() if ln.strip()]
    if not lines:
        return {}
    try:
        result = json.loads(lines[-1])
    except json.JSONDecodeError:
        return {"status": "unparsable", "stdout_tail": lines[-1][:200]}
    return result if isinstance(result, dict) else {"status": "unparsable"}


def _first_executable(candidates: list[str]) -> str | None:
    return next((c for c in candidates if c and os.path.isfile(c) and os.access(c, os.X_OK)), None)


def _local(name: str) -> tuple[tuple[str, ...] | None, str]:
    env = os.environ.get(f"{name.upper()}_SILVER_CMD")
    if env:
        argv = tuple(shlex.split(env))
        if argv and (shutil.which(argv[0]) or os.access(argv[0], os.X_OK)):
            return argv, ""
        return None, f"{name.upper()}_SILVER_CMD={env!r} is not executable"
    executable = f"{name}-silver"
    found = _first_executable(_local_candidates(name, executable)) or shutil.which(executable)
    if found:
        return (found,), ""
    return None, f"{name} engine not found ({_INSTALL_HINTS[name]})"


_INSTALL_HINTS = {
    "duckdb": "set DUCKDB_SILVER_CMD or `uv sync` in processors/duckdb/silver",
    "spark": "set SPARK_SILVER_CMD or `make venv` in processors/spark/silver (needs a JRE 17+)",
    "rust": "set RUST_SILVER_CMD or CARGO_TARGET_DIR, or `cargo build` in processors/rust/silver",
}


def _local_candidates(name: str, executable: str) -> list[str]:
    if name != "rust":
        return [os.path.join(PROCESSORS, name, "silver", ".venv", "bin", executable)]
    target_dirs = [
        os.environ.get("CARGO_TARGET_DIR", ""),
        os.path.join(PROCESSORS, "rust", "silver", "target"),
    ]
    return [
        os.path.join(t, profile, executable) for t in target_dirs if t for profile in ("release", "debug")
    ]


def _docker(name: str) -> tuple[tuple[str, ...] | None, str]:
    image = os.environ.get(f"{name.upper()}_SILVER_IMAGE")
    if not image:
        reg = os.environ.get("IMAGE_REGISTRY", "")
        image = f"{reg + '/' if reg else ''}{name}-silver:{os.environ.get('IMAGE_TAG', 'dev')}"
    if not shutil.which("docker"):
        return None, "docker not installed"
    inspect = subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, text=True, check=False
    )
    if inspect.returncode == 0:
        return ("docker", "run", "--rm", image), ""
    if "daemon" in inspect.stderr:
        return None, f"{name}: docker daemon not reachable"
    return None, f"{name}: image {image} not found (make image)"


def resolve(name: str, runner: str | None = None) -> tuple[Engine | None, str]:
    """The engine, or None and the reason it is missing (see `required`)."""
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


def required() -> bool:
    """Whether a missing engine is a failure: always in CI, else only for engines named in ENGINES."""
    return bool(os.environ.get("CI") or os.environ.get("ENGINES"))


def selected() -> list[str]:
    raw = os.environ.get("ENGINES", "") or ",".join(ENGINES)
    return [e.strip() for e in raw.replace(" ", ",").split(",") if e.strip()]
