"""DuckDB extensions: install at build time, only LOAD at run time.

The processor needs three extensions that are not built into the ``duckdb`` wheel:
``postgres_scanner``, ``mysql_scanner`` and ``httpfs`` (S3). They are installed once into
an extension directory (the Docker image bakes them in) and the runtime never downloads
anything (``autoinstall_known_extensions = false``).

Two install sources:

* ``pypi`` (default): the ``duckdb-extension-<name>`` wheels on PyPI carry the official,
  DuckDB-signed binaries. Works wherever a PyPI mirror is reachable.
* ``official``: ``INSTALL <name>`` from extensions.duckdb.org, or from a mirror given with
  ``--repository``.

Either way DuckDB verifies the extension signature (``allow_unsigned_extensions`` stays
false), so a tampered binary is refused at install and at load time.

Command line (``duckdb-bronze-extensions``)::

    duckdb-bronze-extensions install [--source pypi|official] [--repository URL] [--dir DIR]
    duckdb-bronze-extensions verify [--dir DIR]
"""

from __future__ import annotations

import argparse
import importlib.util
import logging
import os
import sys
from pathlib import Path
from typing import Final

import duckdb

from duckdb_bronze import sql

REQUIRED: Final = ("postgres_scanner", "mysql_scanner", "httpfs")
DIR_ENV: Final = "DUCKDB_BRONZE_EXTENSION_DIR"

ConfigValue = str | bool | int | float | list[str]  # a duckdb.connect(config=...) value

log = logging.getLogger(__name__)


class ExtensionError(RuntimeError):
    """An extension could not be installed or loaded."""


def extension_directory(override: str | None = None) -> str | None:
    """Directory holding installed extensions; ``None`` means DuckDB's default (~/.duckdb)."""
    return override or os.environ.get(DIR_ENV) or None


def duckdb_version() -> str:
    """``v2.0.0``-style version used in extension paths."""
    return "v" + duckdb.__version__.split("-")[0]


def base_config(directory: str | None = None) -> dict[str, ConfigValue]:
    """Connection settings that make every extension local, signed and explicit."""
    config: dict[str, ConfigValue] = {
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
        "allow_community_extensions": False,
        "allow_unsigned_extensions": False,
    }
    resolved = extension_directory(directory)
    if resolved:
        config["extension_directory"] = resolved
    return config


def load(con: duckdb.DuckDBPyConnection, name: str) -> None:
    """LOAD an installed extension, with a fix-it hint when it is missing."""
    try:
        con.execute(f"LOAD {name}")
    except duckdb.Error as exc:
        where = extension_directory() or "~/.duckdb/extensions"
        raise ExtensionError(
            f"DuckDB extension {name!r} is not installed in {where} ({exc}). "
            f"Install it with: duckdb-bronze-extensions install --dir {where}"
        ) from exc


def pypi_extension_file(name: str) -> Path:
    """Path of the extension binary shipped by the ``duckdb-extension-<name>`` wheel."""
    module = f"duckdb_extension_{name}"
    spec = importlib.util.find_spec(module)
    if spec is None or not spec.submodule_search_locations:
        package = "duckdb-extension-" + name.replace("_", "-")
        raise ExtensionError(f"python package {package} is not installed (pip install {package})")
    root = Path(next(iter(spec.submodule_search_locations)))
    path = root / "extensions" / duckdb_version() / f"{name}.duckdb_extension"
    if not path.is_file():
        found = sorted(p.name for p in (root / "extensions").glob("*"))
        raise ExtensionError(
            f"{module} has no build for DuckDB {duckdb_version()} (has: {found}); "
            "duckdb and duckdb-extension-* must be one version (uv.lock)"
        )
    return path


def install(source: str = "pypi", directory: str | None = None, repository: str | None = None) -> None:
    """Install every required extension into ``directory`` (verifying signatures)."""
    if directory:
        Path(directory).mkdir(parents=True, exist_ok=True)
    with duckdb.connect(config=base_config(directory)) as con:
        for name in REQUIRED:
            if source == "pypi":
                statement = f"FORCE INSTALL {sql.literal(str(pypi_extension_file(name)))}"
            elif repository:
                statement = f"FORCE INSTALL {name} FROM {sql.literal(repository)}"
            else:
                statement = f"FORCE INSTALL {name}"
            log.info("installing %s (%s)", name, source)
            try:
                con.execute(statement)
            except duckdb.Error as exc:
                raise ExtensionError(f"cannot install {name}: {exc}") from exc


def verify(directory: str | None = None) -> list[tuple[str, str, str]]:
    """LOAD every required extension in a fresh connection; return (name, version, path)."""
    with duckdb.connect(config=base_config(directory)) as con:
        for name in REQUIRED:
            load(con, name)
        rows = con.execute(
            "SELECT extension_name, extension_version, install_path FROM duckdb_extensions() "
            "WHERE loaded AND extension_name IN (SELECT unnest($names)) ORDER BY 1",
            {"names": list(REQUIRED)},
        ).fetchall()
    return [(str(a), str(b), str(c)) for a, b, c in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="duckdb-bronze-extensions", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    inst = sub.add_parser("install", help="install the required extensions")
    inst.add_argument("--source", choices=("pypi", "official"), default="pypi")
    inst.add_argument("--repository", help="custom extension repository URL (with --source official)")
    inst.add_argument("--dir", help=f"extension directory (default: ${DIR_ENV} or ~/.duckdb)")
    ver = sub.add_parser("verify", help="load every required extension")
    ver.add_argument("--dir", help=f"extension directory (default: ${DIR_ENV} or ~/.duckdb)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    try:
        if args.command == "install":
            install(args.source, args.dir, args.repository)
        for name, version, path in verify(args.dir):
            print(f"{name}\t{version}\t{path}")
    except ExtensionError as exc:
        return _report_failure(exc)
    return 0


def _report_failure(exc: ExtensionError) -> int:
    log.error("%s", exc)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
