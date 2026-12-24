"""Report the columns of the lake that nobody described.

    check_columns.py DEFINITIONS --domain commerce [--run 20261221T021700] [--save] [--stop]

Compares the columns that each bronze and silver job really wrote, which its run record lists
(processors/*_JOB_SPEC.md, "Run log"), and those of every Delta table that CDC keeps, with the
definitions of analytics/tables. DEFINITIONS is that folder, or a JSON file with the definitions by
path. Only names are read, never a row. What it finds is a report: the exit code stays 0, unless
--stop is given.

The pipeline runs this file in the image of duckdb-silver, so it needs only Python, pyarrow and yaml.
Environment: LAKE_BUCKET, LAKE_SILVER_URI and LAKE_QUALITY_URI (ConfigMap lake-config), or --lake for
a lake of your own. Findings go to stderr, the report to stdout as JSON (format: analytics/README.md).
Exit codes: 0 checked, 1 the lake cannot be read or written, 2 wrong usage or definitions, 3 --stop.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import yaml
from pyarrow import fs

REPORT_VERSION = 1
# Words of a column name that usually mean a person. They only mark a column in the report: a person
# decides, with `personal: true` in the definition.
PERSONAL_WORDS = (
    *("customer", "recipient", "contact", "user", "username", "login"),
    *("first_name", "last_name", "full_name", "middle_name", "surname"),
    *("email", "e_mail", "mail", "phone", "telephone", "mobile", "ip"),
    *("address", "street", "complement", "district", "city", "town", "postal", "postcode", "zip"),
    *("location", "latitude", "longitude", "tracking"),
    *("birth", "birthday", "birthdate", "age", "gender", "nationality"),
    *("tax_id", "cpf", "cnpj", "ssn", "passport", "document", "card", "iban"),
    *("note", "comment", "description", "metadata", "payload"),  # free text and JSON can hold anything
    *("locale", "segment", "tag", "preference", "loyalty", "marketing"),  # what a shop knows of a customer
    *("items", "provider_reference"),  # what somebody bought, and the number of the payment elsewhere
)
_PERSONAL = re.compile(rf"_(?:{'|'.join(PERSONAL_WORDS)})(?:s|es)?_")
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")

# The type names of Delta that differ from those of the run records.
DELTA_TYPES = {
    "long": "bigint",
    "integer": "int",
    "short": "smallint",
    "byte": "tinyint",
    "timestamp_ntz": "timestamp",
}
COMMIT = re.compile(r"(\d{20})\.json")
CHECKPOINT = re.compile(r"(\d{20})\.checkpoint(\.\d+\.\d+)?\.parquet")

log = logging.getLogger("check_columns")


class UsageError(Exception):
    """The options, the environment or the definitions are wrong."""


class LakeError(Exception):
    """The lake cannot be read or written."""


class Unknown(Exception):  # noqa: N818  # an answer, not an error
    """The lake does not say which columns were written. The message is the reason."""


def sounds_personal(name: str) -> bool:
    words = "_".join(_WORD.findall(name)).lower()
    return _PERSONAL.search(f"_{words}_") is not None


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    source: str | None = None  # silver records only: the name in bronze


@dataclass
class Finding:
    """What is known about one table: one entry of `tables` in the report."""

    table: str
    kind: str  # batch or cdc
    status: str = "described"  # or differs, not_described, unknown
    reason: str | None = None
    run_id: str | None = None
    written_at: str | None = None
    columns: int | None = None
    new: list[dict[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    sounds_personal: list[str] = field(default_factory=list)

    def compare(self, written: Sequence[Column], described: Iterable[str]) -> Finding:
        names = {column.name for column in written}
        wanted = list(described)
        self.missing = [name for name in wanted if name not in names]
        return self.add_new([column for column in written if column.name not in wanted])

    def add_new(self, columns: Iterable[Column]) -> Finding:
        self.new = [{"name": column.name, "type": column.type} for column in columns]
        self.sounds_personal = [column["name"] for column in self.new if sounds_personal(column["name"])]
        self.status = "differs" if self.new or self.missing else "described"
        return self

    def nobody_described(self, written: Iterable[Column], reason: str) -> Finding:
        """Said once for the table: a line per column would hide the tables that matter."""
        self.status, self.reason = "not_described", reason
        self.sounds_personal = [column.name for column in written if sounds_personal(column.name)]
        return self

    def is_unknown(self, reason: Unknown) -> Finding:
        self.status, self.reason = "unknown", str(reason)
        return self


class Lake:
    """Files and folders of the lake, on S3 or on disk, by URI."""

    def __init__(self, environment: Mapping[str, str], root: str | None = None) -> None:
        if root:
            uris = {name: f"{root.rstrip('/')}/{name}" for name in ("_runs", "silver", "quality")}
        else:
            uris = _uris_of(environment)
        self.runs, self.silver, self.quality = uris["_runs"], uris["silver"], uris["quality"]
        self._on_s3 = self.runs.startswith("s3://")
        self._files = _s3(environment) if self._on_s3 else fs.LocalFileSystem()

    def folders(self, uri: str) -> list[str]:
        return self._names(uri, fs.FileType.Directory)

    def files(self, uri: str) -> list[str]:
        return self._names(uri, fs.FileType.File)

    def _names(self, uri: str, kind: fs.FileType) -> list[str]:
        selector = fs.FileSelector(self._path(uri), allow_not_found=True)
        try:
            found = self._files.get_file_info(selector)
        except OSError as error:
            raise LakeError(f"cannot list {uri}: {error}") from error
        return sorted(info.base_name for info in found if info.type == kind)

    def read(self, uri: str) -> bytes:
        try:
            with self._files.open_input_stream(self._path(uri)) as stream:
                return bytes(stream.read())
        except OSError as error:
            raise LakeError(f"cannot read {uri}: {error}") from error

    def write(self, uri: str, content: bytes) -> None:
        path = self._path(uri)
        try:
            if not self._on_s3:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            with self._files.open_output_stream(path) as stream:
                stream.write(content)
        except OSError as error:
            raise LakeError(f"cannot write {uri}: {error}") from error

    @staticmethod
    def _path(uri: str) -> str:
        return uri.removeprefix("s3://") if uri.startswith("s3://") else os.path.abspath(uri)


def _uris_of(environment: Mapping[str, str]) -> dict[str, str]:
    """The run records have no variable of their own (k8s/RUNTIME_CONTRACT.md, `lake-config`)."""
    try:
        return {
            "_runs": f"s3://{environment['LAKE_BUCKET']}/_runs",
            "silver": environment["LAKE_SILVER_URI"].rstrip("/"),
            "quality": environment["LAKE_QUALITY_URI"].rstrip("/"),
        }
    except KeyError as missing:
        raise UsageError(f"{missing} is not set; --lake gives the root of a lake instead") from None


def _s3(environment: Mapping[str, str]) -> fs.S3FileSystem:
    """The settings of lake-config; the keys come from the AWS default chain (IRSA, environment)."""
    settings: dict[str, str] = {}
    if region := environment.get("AWS_REGION") or environment.get("AWS_DEFAULT_REGION"):
        settings["region"] = region
    if endpoint := environment.get("AWS_ENDPOINT_URL_S3") or environment.get("AWS_ENDPOINT_URL"):
        settings["scheme"], _, host = endpoint.partition("://")
        settings["endpoint_override"] = host.rstrip("/")
    return fs.S3FileSystem(**settings)


class RunRecord:
    """The record of a run that wrote its table: the job, and the columns it wrote."""

    def __init__(self, record: Mapping[str, Any]) -> None:
        job = record["job"]
        self.result: Mapping[str, Any] = record["result"]
        self.reads = str(job["source"].get("path", "")).rstrip("/")  # empty for bronze
        self.writes = str(job["target"]["path"]).rstrip("/")
        # The bronze columns that the job leaves out by name: somebody has decided about them.
        self.excluded = frozenset((job.get("transform") or {}).get("exclude") or ())
        self.columns = tuple(
            Column(item["name"], item["type"], item.get("source"))
            for item in self.result.get("columns") or ()
        )

    @property
    def wrote(self) -> bool:
        return self.result.get("status") == "ok"

    @property
    def finished_at(self) -> str:
        return str(self.result.get("finished_at") or "")


class RunRecords:
    """The records below `_runs/<layer>/<domain>/<table>/<run>/`."""

    def __init__(self, lake: Lake, domain: str, run: str | None) -> None:
        self._lake = lake
        self._domain = domain
        self._run = run

    def tables(self, layer: str) -> set[str]:
        return set(self._lake.folders(f"{self._lake.runs}/{layer}/{self._domain}"))

    def of(self, layer: str, table: str) -> RunRecord:
        """The last attempt of the run that wrote the table; without a run, of the newest one."""
        folder = f"{self._lake.runs}/{layer}/{self._domain}/{table}"
        run = self._run or next(reversed(self._lake.folders(folder)), None)
        found = [] if run is None else self._read(f"{folder}/{run}")
        if not found:
            raise Unknown("there is no record of the job that writes it" + (f" in run {run}" if run else ""))
        written = [record for record in found if record.wrote]
        if not written:
            raise Unknown(f"the job that writes it failed in run {run}")
        last = max(written, key=lambda record: record.finished_at)
        if not last.columns:
            raise Unknown("the run record lists no columns: the image of the job is too old")
        return last

    def _read(self, folder: str) -> list[RunRecord]:
        names = [name for name in self._lake.files(folder) if name.endswith(".json")]
        try:
            return [RunRecord(json.loads(self._lake.read(f"{folder}/{name}"))) for name in names]
        except (ValueError, KeyError, TypeError) as error:
            raise Unknown(f"a record in {folder} cannot be read: {type(error).__name__} {error}") from error


class DeltaTables:
    """The tables that CDC keeps in silver, and their columns now, from the log of each table.

    The log is read here because the image has no Delta library: the schema is in the newest `metaData`
    entry, which is in a commit since the last checkpoint or in the checkpoint."""

    def __init__(self, lake: Lake) -> None:
        self._lake = lake

    @cached_property
    def names(self) -> list[str]:
        """`<domain>/<table>` of every Delta table of the layer, so that a new one is noticed."""
        root = self._lake.silver
        candidates = [f"{d}/{t}" for d in self._lake.folders(root) for t in self._lake.folders(f"{root}/{d}")]
        return [name for name in candidates if "_delta_log" in self._lake.folders(f"{root}/{name}")]

    def columns(self, name: str) -> list[Column]:
        entries = self._newest_first(f"{self._lake.silver}/{name}/_delta_log")
        try:
            schema = next(entry["metaData"]["schemaString"] for entry in entries if entry.get("metaData"))
            return [Column(item["name"], _delta_type(item["type"])) for item in json.loads(schema)["fields"]]
        except StopIteration:
            raise Unknown("the log of the Delta table names no schema") from None
        except (ValueError, KeyError, TypeError) as error:
            raise Unknown(f"the log of the Delta table cannot be read: {error}") from error

    def _newest_first(self, folder: str) -> Iterator[Mapping[str, Any]]:
        files = self._lake.files(folder)
        checkpoints = [name for name in files if CHECKPOINT.fullmatch(name)]
        start = max((name[:20] for name in checkpoints), default="")
        commits = [name for name in files if COMMIT.fullmatch(name) and name[:20] > start]
        for name in reversed(commits):
            yield from map(json.loads, self._lake.read(f"{folder}/{name}").splitlines())
        for name in checkpoints:
            if name.startswith(start):
                content = pa.BufferReader(self._lake.read(f"{folder}/{name}"))
                yield from pq.read_table(content, columns=["metaData"]).to_pylist()


def _delta_type(kind: Any) -> str:
    return DELTA_TYPES.get(kind, kind) if isinstance(kind, str) else "other"


class ColumnCheck:
    """Every table that one run of a domain's pipeline writes, and every table of CDC."""

    def __init__(self, definitions: Mapping[str, Any], lake: Lake, domain: str, run: str | None) -> None:
        self._described = {path: _column_names(path, item) for path, item in definitions.items()}
        self._domain = domain
        self._records = RunRecords(lake, domain, run)
        self._delta = DeltaTables(lake)
        self._readers: dict[str, RunRecord] = {}  # the silver jobs of this run, by table
        self._some_silver_is_unknown = False

    def findings(self) -> list[Finding]:
        silver = [self._silver(name) for name in self._silver_tables()]
        # After silver: what became of a bronze column is in the record of the job that reads it.
        bronze = [self._bronze(name) for name in self._bronze_tables()]
        return [*bronze, *silver, *(self._cdc(name) for name in self._delta.names)]

    def _silver_tables(self) -> list[str]:
        prefix = f"silver/{self._domain}/"
        described = {path.removeprefix(prefix) for path in self._described if path.startswith(prefix)}
        by_cdc = {name.removeprefix(f"{self._domain}/") for name in self._delta.names}
        return sorted((described | self._records.tables("silver")) - by_cdc)

    def _bronze_tables(self) -> list[str]:
        read = {reader.reads.rsplit("/", 1)[-1] for reader in self._readers.values()}
        return sorted(self._records.tables("bronze") | read)

    def _written(self, layer: str, name: str) -> tuple[Finding, RunRecord | None]:
        finding = Finding(f"{layer}.{self._domain}.{name}", "batch")
        try:
            record = self._records.of(layer, name)
        except Unknown as reason:
            return finding.is_unknown(reason), None
        finding.columns = len(record.columns)
        finding.run_id = record.result.get("run_id")
        finding.written_at = record.finished_at or None
        return finding, record

    def _silver(self, name: str) -> Finding:
        finding, record = self._written("silver", name)
        if record is None:
            self._some_silver_is_unknown = True
            return finding
        self._readers[name] = record
        return self._against(finding, record.columns, f"silver/{self._domain}/{name}")

    def _cdc(self, name: str) -> Finding:
        finding = Finding(f"silver.{name.replace('/', '.')}", "cdc")
        try:
            written = self._delta.columns(name)
        except Unknown as reason:
            return finding.is_unknown(reason)
        finding.columns = len(written)
        return self._against(finding, written, f"silver/{name}")

    def _against(self, finding: Finding, written: Sequence[Column], path: str) -> Finding:
        if path not in self._described:
            return finding.nobody_described(written, f"nobody described this table: no {path}.yaml")
        return finding.compare(written, self._described[path])

    def _bronze(self, name: str) -> Finding:
        """A bronze table has no definition: its columns are described where silver keeps them."""
        finding, record = self._written("bronze", name)
        if record is None:
            return finding
        readers = {table: job for table, job in self._readers.items() if job.reads == record.writes}
        if not readers and self._some_silver_is_unknown:
            return finding.is_unknown(Unknown("no silver job with a record of this run reads it"))
        paths = {table: f"silver/{self._domain}/{table}" for table in readers}
        described = {t: self._described[path] for t, path in paths.items() if path in self._described}
        if not described:
            return finding.nobody_described(record.columns, "no described silver table is made from it")
        known = {
            column.source
            for table in described
            for column in readers[table].columns
            if column.name in described[table]
        }
        excluded = frozenset().union(*(job.excluded for job in readers.values()))
        rest = [column for column in record.columns if column.name not in known]
        finding.left_out = [column.name for column in rest if column.name in excluded]
        return finding.add_new(column for column in rest if column.name not in excluded)


def _column_names(path: str, definition: Any) -> list[str]:
    try:
        return [str(column["name"]) for column in definition["columns"]]
    except (KeyError, TypeError) as error:
        raise UsageError(f"{path}: {type(error).__name__} {error}") from error


def read_definitions(path: Path) -> dict[str, Any]:
    try:
        if path.is_file():
            found = dict(json.loads(path.read_text(encoding="utf-8")))
        else:
            files = {file.relative_to(path).with_suffix("").as_posix(): file for file in path.rglob("*.yaml")}
            found = {name: yaml.safe_load(file.read_text(encoding="utf-8")) for name, file in files.items()}
    except (OSError, ValueError, TypeError, yaml.YAMLError) as error:
        raise UsageError(f"{path}: {error}") from error
    # Without definitions every table would look undescribed: a wrong path must not look like a finding.
    if not found:
        raise UsageError(f"there are no definitions in {path}")
    return found


def make_report(findings: Sequence[Finding], domain: str, run: str | None) -> dict[str, Any]:
    states = ("described", "differs", "not_described", "unknown")
    return {
        "version": REPORT_VERSION,
        "domain": domain,
        "run": run,
        "checked_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": {
            **{state: sum(finding.status == state for finding in findings) for state in states},
            "new_columns": sum(len(finding.new) for finding in findings),
            "missing_columns": sum(len(finding.missing) for finding in findings),
        },
        "tables": [asdict(finding) for finding in findings],
    }


def lines(finding: Finding) -> Iterator[str]:
    """What a person has to know about the table; nothing when it is described."""
    if finding.status == "unknown":
        yield f"{finding.table}: unknown: {finding.reason}"
    if finding.status == "not_described":
        names = ", ".join(finding.sounds_personal)
        yield f"{finding.table}: {finding.reason}" + (
            f"; these columns sound personal: {names}" if names else ""
        )
    for column in finding.new:
        personal = ", and its name sounds personal" if column["name"] in finding.sounds_personal else ""
        yield f"{finding.table}: new column {column['name']} ({column['type']}) is not described{personal}"
    for name in finding.missing:
        yield f"{finding.table}: column {name} is described, but was not written"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="check_columns.py", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("definitions", type=Path, help="analytics/tables, or a JSON file made from it")
    parser.add_argument("--domain", required=True, help="the domain whose batch tables are checked")
    parser.add_argument("--run", help="the folder of the run in _runs (ts_nodash); default: the newest")
    parser.add_argument("--lake", help="root of the lake: s3://bucket or a folder; default: the environment")
    parser.add_argument(
        "--save", action="store_true", help="keep the report in <quality>/columns/<domain>/<run>.json"
    )
    parser.add_argument(
        "--stop", action="store_true", help="exit 3 for a new column or an unknown table; off by default"
    )
    return parser


def check(options: argparse.Namespace, environment: Mapping[str, str]) -> int:
    if options.save and not options.run:
        raise UsageError("--save needs --run, which names the file")
    lake = Lake(environment, options.lake)
    findings = ColumnCheck(
        read_definitions(options.definitions), lake, options.domain, options.run
    ).findings()
    report = make_report(findings, options.domain, options.run)
    for finding in findings:
        for line in lines(finding):
            log.warning("%s", line)
    if options.save:
        text = json.dumps(report, ensure_ascii=False)
        lake.write(f"{lake.quality}/columns/{options.domain}/{options.run}.json", text.encode())
    print(json.dumps(report, ensure_ascii=False))
    if options.stop and any(finding.new or finding.status == "unknown" for finding in findings):
        log.error("stopped by --stop: a new column must be described or left out; unknown was not checked")
        return 3
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    try:
        return check(options, os.environ)
    except (UsageError, LakeError) as error:
        sys.stderr.write(f"ERROR {error}\n")
        return 2 if isinstance(error, UsageError) else 1


if __name__ == "__main__":
    sys.exit(main())
