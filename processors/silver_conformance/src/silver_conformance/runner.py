"""Run a case on one engine into a normalised document, and compare documents with golden files."""

from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
from typing import Any

from . import canon
from .cases import Case, ValueAllowance
from .engines import ENGINE_OPTIONS, Engine

GOLDEN_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "golden"))
DATASETS = ("silver", "quarantine")


def substitute(obj: Any, paths: dict[str, str]) -> Any:
    if isinstance(obj, str):
        for key, real in (("@B", paths["bronze"]), ("@S", paths["silver"]), ("@Q", paths["quarantine"])):
            if obj == key:
                return real
        return obj
    if isinstance(obj, list):
        return [substitute(v, paths) for v in obj]
    if isinstance(obj, dict):
        return {k: substitute(v, paths) for k, v in obj.items()}
    return obj


def prepare_job(job: dict[str, Any], paths: dict[str, str]) -> dict[str, Any]:
    j = substitute(copy.deepcopy(job), paths)
    j.setdefault("engine_options", copy.deepcopy(ENGINE_OPTIONS))
    return j


def run_case(case: Case, engine: Engine, workdir: str | None = None) -> dict[str, Any]:
    """Run every job of the case on one engine, on a fresh lake, and return the normalised document."""
    base = tempfile.mkdtemp(prefix=f"conf-{case.name}-{engine.name}-", dir=workdir)
    base = os.path.realpath(base)
    paths = {k: os.path.join(base, k) for k in ("bronze", "silver", "quarantine")}
    try:
        runs = []
        for i, job in enumerate(case.jobs):
            case.setup(paths["bronze"], i)
            code, res, err = engine.run(prepare_job(job, paths), mount=base)
            entry: dict[str, Any] = {"exit_code": code, "result": canon.normalise_result(res, paths)}
            runs.append(entry)
            if res.get("status") in (None, "unparsable"):
                entry["stderr_tail"] = err[-2000:]
        doc: dict[str, Any] = {"case": case.name, "runs": runs}
        for name in DATASETS:
            doc[name] = canon.read_dataset(paths[name])
        return doc
    finally:
        shutil.rmtree(base, ignore_errors=True)


def strip_debug(doc: dict[str, Any]) -> dict[str, Any]:
    d = copy.deepcopy(doc)
    for r in d.get("runs", []):
        r.pop("stderr_tail", None)
    return d


# ---------------------------------------------------------------- hash self-check


def hash_columns(case: Case, dataset: dict[str, Any], table: str) -> list[str] | None:
    """Columns hashed, in order, or None when they cannot be known from the files alone."""
    if not case.jobs:
        return None
    audit = case.jobs[-1].get("audit", {})
    if not audit.get("record_hash"):
        return None
    if audit.get("record_hash_columns"):
        return list(audit["record_hash_columns"])
    if case.hash_columns:
        return list(case.hash_columns)
    if dataset.get("partition_by") and table == "silver":
        return None
    skip = (*canon.AUDIT_COLUMNS, canon.REJECTION)
    return [c[0] for c in dataset["schema"] if c[0] not in skip]


def check_hashes(case: Case, doc: dict[str, Any]) -> list[str]:
    """Every `_record_hash` must be the SHA-256 of the row's own canonical values (spec: Audit).
    This checks each engine against the spec directly, independently of the golden files."""
    problems: list[str] = []
    for table in DATASETS:
        ds = doc.get(table)
        if not ds or not ds["rows"] or "_record_hash" not in ds["rows"][0]:
            continue
        cols = hash_columns(case, ds, table)
        if cols is None:
            continue
        for r in ds["rows"]:
            want = canon.record_hash([r.get(c) for c in cols])
            if r["_record_hash"] != want:
                problems.append(
                    f"{table}: _record_hash {r['_record_hash']} is not the hash of the row's values "
                    f"({want}) for row {r}"
                )
    return problems


# ---------------------------------------------------------------- comparison


def apply_allowances(case: Case, engine: str, doc: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Map the documented, allowed values of `engine` back to the golden ones (and recompute the
    row's hash over the mapped values). Returns the mapped document and notes of what was applied."""
    out = copy.deepcopy(doc)
    notes: list[str] = []
    for a in case.allowances:
        if a.engine != engine:
            continue
        ds = out.get(a.table)
        if not ds:
            continue
        cols = hash_columns(case, ds, a.table)
        for r in ds["rows"]:
            if r.get(a.column) != a.allowed or any(r.get(k) != v for k, v in a.where):
                continue
            r[a.column] = a.golden
            if "_record_hash" in r and cols is not None:
                r["_record_hash"] = canon.record_hash([r.get(c) for c in cols])
            notes.append(f"allowance ({a.spec}): {a.table}.{a.column} {a.allowed} accepted for golden {a.golden}")
        ds["rows"].sort(key=canon.row_key)
    return out, notes


def diff(golden: Any, actual: Any, path: str = "") -> list[str]:
    """Readable differences between two JSON-like documents (rows compared as sorted multisets)."""
    if isinstance(golden, dict) and isinstance(actual, dict):
        out: list[str] = []
        for k in sorted(set(golden) | set(actual)):
            if k not in actual:
                out.append(f"{path}.{k}: missing (golden {json.dumps(golden[k])[:300]})")
            elif k not in golden:
                out.append(f"{path}.{k}: unexpected {json.dumps(actual[k])[:300]}")
            elif k == "rows" and isinstance(golden[k], list):
                out += diff_rows(golden[k], actual[k], f"{path}.rows")
            else:
                out += diff(golden[k], actual[k], f"{path}.{k}")
        return out
    if isinstance(golden, list) and isinstance(actual, list) and len(golden) == len(actual):
        out = []
        for i, (g, a) in enumerate(zip(golden, actual, strict=True)):
            out += diff(g, a, f"{path}[{i}]")
        return out
    if golden != actual:
        return [f"{path}: golden {json.dumps(golden)[:300]} != actual {json.dumps(actual)[:300]}"]
    return []


def diff_rows(golden: list[dict[str, Any]], actual: list[dict[str, Any]], path: str) -> list[str]:
    g = [json.dumps(r, sort_keys=True) for r in golden]
    a = [json.dumps(r, sort_keys=True) for r in actual]
    missing = [r for r in g if r not in a or g.count(r) > a.count(r)]
    extra = [r for r in a if r not in g or a.count(r) > g.count(r)]
    out = [f"{path}: missing row {r}" for r in dict.fromkeys(missing)]
    out += [f"{path}: unexpected row {r}" for r in dict.fromkeys(extra)]
    if not out and g != a:
        out.append(f"{path}: same rows, different multiplicity")
    return out


def golden_path(case: Case, engine: str | None = None) -> str:
    """The case's golden file; `<case>.<engine>.json` for an engine listed in `engine_golden`."""
    if engine and engine in case.engine_golden:
        return os.path.join(GOLDEN_DIR, f"{case.name}.{engine}.json")
    return os.path.join(GOLDEN_DIR, f"{case.name}.json")


def load_golden(case: Case, engine: str | None = None) -> dict[str, Any] | None:
    p = golden_path(case, engine)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        doc: dict[str, Any] = json.load(f)
    for k in ("description", "engine", "reason"):
        doc.pop(k, None)
    return doc


def spec_hashes(case: Case, doc: dict[str, Any]) -> dict[str, Any]:
    """The document with every `_record_hash` recomputed from its row's canonical values, so that
    a golden file always holds the spec's hash even where the engine that produced it does not."""
    d = copy.deepcopy(doc)
    for table in DATASETS:
        ds = d.get(table)
        if not ds:
            continue
        cols = hash_columns(case, ds, table)
        for r in ds["rows"]:
            if "_record_hash" in r and cols is not None:
                r["_record_hash"] = canon.record_hash([r.get(c) for c in cols])
        ds["rows"].sort(key=canon.row_key)
    return d


def save_golden(case: Case, doc: dict[str, Any], engine: str | None = None) -> str:
    os.makedirs(GOLDEN_DIR, exist_ok=True)
    p = golden_path(case, engine)
    body: dict[str, Any] = {"description": case.description}
    if engine and engine in case.engine_golden:
        body["engine"] = engine
        body["reason"] = case.engine_golden[engine]
    body.update(spec_hashes(case, strip_debug(doc)))
    with open(p, "w", encoding="utf-8") as f:
        json.dump(body, f, indent=1, sort_keys=False, ensure_ascii=False)
        f.write("\n")
    return p


def check(case: Case, engine: str, doc: dict[str, Any], golden: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(problems, notes): golden differences after allowances, plus hash self-check failures."""
    problems = check_hashes(case, doc)
    mapped, notes = apply_allowances(case, engine, doc)
    problems += diff(golden, strip_debug(mapped))
    return problems, notes


__all__ = ["ValueAllowance", "check", "load_golden", "run_case", "save_golden"]
