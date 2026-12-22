#!/usr/bin/env python3
"""Aggregate the results of a workflow's jobs into one required status check.

Branch protection requires only `ci-success`. A job that a change does not affect is skipped and must
not block the merge; a job that failed, was cancelled, or was skipped although the change affects it
must. The `ci-success` job runs with `if: always()` and calls:

    NEEDS_JSON='${{ toJSON(needs) }}' ci_success.py [--require JOB,...] [--expect JOB=OUTPUT[:NAME]]...
                                                    [--may-skip JOB,...]

Rules:
  - a job must be `success` or `skipped`, anything else fails;
  - `skipped` needs a reason:
      --require   never: these jobs must succeed;
      --expect    JOB=OUTPUT: only when the JSON list OUTPUT of the job `changes` is empty;
                  JOB=OUTPUT:NAME: only when NAME is not in that list;
      --may-skip  always;
  - a job named in an option but not in `needs`, or an output that is missing or no list, fails;
  - an empty `needs` is an error (the aggregator must depend on every job).

Writes a Markdown table to $GITHUB_STEP_SUMMARY when set. Exit 0 ok, 1 failed, 2 usage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any

Needs = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Expectation:
    """`job` must run when the list `output` of `changes` has `name` (None: has anything)."""

    job: str
    output: str
    name: str | None = None

    @classmethod
    def parse(cls, text: str) -> Expectation:
        job, equals, rest = text.partition("=")
        output, colon, name = rest.partition(":")
        if not (job and equals and output) or (colon and not name):
            raise argparse.ArgumentTypeError(f"{text!r}: expected JOB=OUTPUT or JOB=OUTPUT:NAME")
        return cls(job, output, name or None)

    def applies(self, needs: Needs) -> bool:
        """Raises ValueError when `changes` did not say what the change affects."""
        outputs = needs.get("changes", {}).get("outputs") or {}
        affected = json.loads(outputs.get(self.output, ""))
        if not isinstance(affected, list):
            raise ValueError(f"{self.output} is not a list")  # noqa: TRY004 - bad data, like bad JSON
        return bool(affected) if self.name is None else self.name in affected


@dataclass(frozen=True)
class Policy:
    """Which jobs may be skipped, and when."""

    required: frozenset[str] = frozenset()
    expected: dict[str, Expectation] = field(default_factory=dict)
    may_skip: frozenset[str] = frozenset()

    def jobs(self) -> set[str]:
        return {*self.required, *self.expected, *self.may_skip}

    def judge(self, job: str, result: str, needs: Needs) -> tuple[bool, str]:
        if result == "success":
            return True, "ok"
        if result in {"failure", "cancelled"}:
            return False, "blocks the merge"
        if result != "skipped":
            return False, f"unexpected result {result!r}"
        return self._judge_skipped(job, needs)

    def _judge_skipped(self, job: str, needs: Needs) -> tuple[bool, str]:
        if job in self.required:
            return False, "required job did not run"
        if job in self.may_skip:
            return True, "ok (may be skipped)"
        if job not in self.expected:
            return False, "skipped, and nothing says that it may be"
        try:
            applies = self.expected[job].applies(needs)
        except ValueError as exc:
            return False, f"skipped, and the outputs of `changes` do not say why ({exc})"
        if applies:
            return False, "skipped although this change affects it"
        return True, "ok (not affected by this change)"


def evaluate(needs: Needs, policy: Policy) -> tuple[bool, list[tuple[str, str, str, bool]]]:
    rows: list[tuple[str, str, str, bool]] = []
    for job in sorted(needs):
        result = str(needs[job].get("result", "unknown"))
        ok, verdict = policy.judge(job, result, needs)
        rows.append((job, result, verdict, ok))
    rows += [(job, "absent", "job is not in needs", False) for job in sorted(policy.jobs() - set(needs))]
    return all(ok for *_, ok in rows), rows


def _names(text: str) -> frozenset[str]:
    return frozenset(name.strip() for name in text.split(",") if name.strip())


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--require", type=_names, default=frozenset(), help="jobs that must succeed")
    parser.add_argument(
        "--expect",
        type=Expectation.parse,
        action="append",
        default=[],
        metavar="JOB=OUTPUT[:NAME]",
        help="job that must succeed when the output of `changes` names it",
    )
    parser.add_argument("--may-skip", type=_names, default=frozenset(), help="jobs that may be skipped")
    return parser


def _report(ok: bool, rows: list[tuple[str, str, str, bool]]) -> None:
    lines = ["### ci-success", "", "| job | result | verdict |", "|---|---|---|"]
    lines += [f"| `{job}` | {result} | {verdict} |" for job, result, verdict, _ in rows]
    lines += ["", "**All required checks passed.**" if ok else "**Some jobs failed: see above.**", ""]
    text = "\n".join(lines)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    for job, result, verdict, job_ok in rows:
        if not job_ok:
            print(f"::error title=ci-success::{job}: {result} ({verdict})", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = _argument_parser().parse_args(argv)
    try:
        needs = json.loads(os.environ.get("NEEDS_JSON", ""))
    except json.JSONDecodeError as exc:
        print(f"ci_success: NEEDS_JSON is not JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(needs, dict) or not needs:
        print("ci_success: NEEDS_JSON must be a non-empty object (toJSON(needs))", file=sys.stderr)
        return 2
    policy = Policy(args.require, {e.job: e for e in args.expect}, args.may_skip)
    ok, rows = evaluate(needs, policy)
    _report(ok, rows)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
