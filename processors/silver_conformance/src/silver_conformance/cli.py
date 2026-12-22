"""`silver-conformance` (or `python -m silver_conformance`): run cases on engines, write golden files.

    silver-conformance list
    silver-conformance run    [--engines duckdb,spark,rust] [--case NAME ...] [--show]
    silver-conformance golden --engine duckdb [--case NAME ...]

`run` exits 1 when an engine differs from a golden file (cases marked xfail for that engine are
reported but do not fail) or a requested engine is missing, 0 otherwise. Engines are requested by
--engines, $ENGINES or CI (all of them); any other missing engine is skipped with the reason.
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="silver-conformance")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("list")
    run = commands.add_parser("run")
    run.add_argument("--engines", default=None, help="comma-separated (default: $ENGINES or all)")
    run.add_argument("--case", action="append")
    run.add_argument("--show", action="store_true", help="print the normalised document of each run")
    golden = commands.add_parser("golden")
    golden.add_argument(
        "--engine",
        default="duckdb",
        help="reference engine (writes <case>.<engine>.json for cases that list it in engine_golden)",
    )
    golden.add_argument("--case", action="append")
    return parser


def list_cases() -> int:
    for c in CASES:
        print(f"{c.name:32} {c.description}")
    return 0


def write_golden(engine_name: str, case_names: list[str] | None) -> int:
    eng, why = engines.resolve(engine_name)
    if eng is None:
        print(f"cannot write golden files: {why}", file=sys.stderr)
        return 2
    for c in _cases(case_names):
        doc = run_case(c, eng)
        for p in check_hashes(c, doc):
            print(f"warning: {c.name}: {p[:200]} (the golden file gets the spec hash)", file=sys.stderr)
        print(save_golden(c, doc, engine_name))
    return 0


class ConformanceReport:
    """Prints OK / XFAIL / FAIL per engine and case; `failed` is set by an unexpected difference."""

    def __init__(self, case_names: list[str] | None, show_documents: bool, required: bool) -> None:
        self.case_names = case_names
        self.show_documents = show_documents
        self.required = required
        self.failed = False

    def run_engine(self, name: str) -> None:
        eng, why = engines.resolve(name)
        if eng is None:
            print(f"{'FAIL' if self.required else 'SKIP'} {name}: {why}")
            self.failed |= self.required
            return
        # Case names are checked only once an engine is available, so a run whose engines are all
        # missing still reports each of them (the CLI's long-standing behaviour).
        for case in _cases(self.case_names):
            self.run_case(name, eng, case)

    def run_case(self, name: str, eng: engines.Engine, case: Case) -> None:
        golden = load_golden(case, name)
        doc = run_case(case, eng)
        if self.show_documents:
            print(json.dumps(doc, indent=1, ensure_ascii=False))
        if golden is None:
            print(f"FAIL {name} {case.name}: no golden file")
            self.failed = True
            return
        problems, notes = check(case, name, doc, golden)
        self._print_outcome(name, case, problems)
        for n in notes:
            print(f"     note: {n}")
        for p in problems:
            print(f"     {p}")
        self.failed |= bool(problems) and name not in case.xfail

    @staticmethod
    def _print_outcome(name: str, case: Case, problems: list[str]) -> None:
        if not problems:
            print(f"OK   {name} {case.name}")
        elif name in case.xfail:
            print(f"XFAIL {name} {case.name} ({case.xfail[name]})")
        else:
            print(f"FAIL {name} {case.name}")


def report(engine_names: str | None, case_names: list[str] | None, show_documents: bool) -> int:
    names = engine_names.split(",") if engine_names else engines.selected()
    conformance = ConformanceReport(
        case_names, show_documents, required=bool(engine_names) or engines.required()
    )
    for name in names:
        conformance.run_engine(name)
    return 1 if conformance.failed else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "list":
        return list_cases()
    if args.cmd == "golden":
        return write_golden(args.engine, args.case)
    return report(args.engines, args.case, args.show)


if __name__ == "__main__":
    sys.exit(main())
