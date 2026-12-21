"""`silver-conformance` (or `python -m silver_conformance`): run cases on engines, write golden files.

    silver-conformance list
    silver-conformance run    [--engines duckdb,spark,rust] [--case NAME ...] [--show]
    silver-conformance golden --engine duckdb [--case NAME ...]

`run` exits 1 when an engine differs from a golden file (cases marked xfail for that engine are
reported but do not fail), 0 otherwise. Missing engines are skipped with the reason.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import engines
from .cases import BY_NAME, CASES, Case
from .runner import check, check_hashes, load_golden, run_case, save_golden


def _cases(names: list[str] | None) -> list[Case]:
    if not names:
        return list(CASES)
    unknown = [n for n in names if n not in BY_NAME]
    if unknown:
        raise SystemExit(f"unknown case(s): {', '.join(unknown)}")
    return [BY_NAME[n] for n in names]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="silver-conformance")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("--engines", default=None, help="comma-separated (default: $ENGINES or all)")
    r.add_argument("--case", action="append")
    r.add_argument("--show", action="store_true", help="print the normalised document of each run")
    g = sub.add_parser("golden")
    g.add_argument(
        "--engine",
        default="duckdb",
        help="reference engine (writes <case>.<engine>.json for cases that list it in engine_golden)",
    )
    g.add_argument("--case", action="append")
    a = ap.parse_args(argv)

    if a.cmd == "list":
        for c in CASES:
            print(f"{c.name:32} {c.description}")
        return 0
    if a.cmd == "golden":
        eng, why = engines.resolve(a.engine)
        if eng is None:
            print(f"cannot write golden files: {why}", file=sys.stderr)
            return 2
        for c in _cases(a.case):
            doc = run_case(c, eng)
            for p in check_hashes(c, doc):
                print(f"warning: {c.name}: {p[:200]} (the golden file gets the spec hash)", file=sys.stderr)
            print(save_golden(c, doc, a.engine))
        return 0

    names = a.engines.split(",") if a.engines else engines.selected()
    failed = False
    for name in names:
        eng, why = engines.resolve(name)
        if eng is None:
            print(f"SKIP {name}: {why}")
            continue
        for c in _cases(a.case):
            golden = load_golden(c, name)
            doc = run_case(c, eng)
            if a.show:
                print(json.dumps(doc, indent=1, ensure_ascii=False))
            if golden is None:
                print(f"FAIL {name} {c.name}: no golden file")
                failed = True
                continue
            problems, notes = check(c, name, doc, golden)
            tag = "OK  " if not problems else ("XFAIL" if name in c.xfail else "FAIL")
            print(f"{tag} {name} {c.name}" + (f" ({c.xfail[name]})" if problems and name in c.xfail else ""))
            for n in notes:
                print(f"     note: {n}")
            for p in problems:
                print(f"     {p}")
            failed |= bool(problems) and name not in c.xfail
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
