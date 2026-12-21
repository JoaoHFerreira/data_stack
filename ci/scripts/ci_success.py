#!/usr/bin/env python3
"""Aggregate the results of a workflow's jobs into one required status check.

Branch protection requires only `ci-success`; path filters skip the jobs a change
does not affect, and a skipped job must not block the merge while a failed or
cancelled one must. The `ci-success` job runs with `if: always()` and calls:

    NEEDS_JSON='${{ toJSON(needs) }}' ci_success.py [--require changes,...]

Rules:
  - any job `failure` or `cancelled` -> fail;
  - `skipped` is fine, except for jobs listed in --require (they must be `success`);
  - an empty `needs` is an error (the aggregator must depend on every job).

Writes a Markdown table to $GITHUB_STEP_SUMMARY when set. Exit 0 ok, 1 failed, 2 usage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

OK = {"success", "skipped"}
BAD = {"failure", "cancelled"}


def evaluate(
    needs: dict[str, dict[str, object]], required: set[str]
) -> tuple[bool, list[tuple[str, str, str]]]:
    rows: list[tuple[str, str, str]] = []
    ok = True
    for job in sorted(needs):
        result = str(needs[job].get("result", "unknown"))
        if result in BAD:
            verdict = "blocks the merge"
            ok = False
        elif job in required and result != "success":
            verdict = "required job did not succeed"
            ok = False
        elif result in OK:
            verdict = "ok" if result == "success" else "ok (not affected by this change)"
        else:
            verdict = f"unexpected result {result!r}"
            ok = False
        rows.append((job, result, verdict))
    missing = sorted(required - set(needs))
    for job in missing:
        rows.append((job, "absent", "required job is not in needs"))
        ok = False
    return ok, rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--require", default="", help="comma-separated jobs that must succeed")
    args = parser.parse_args(argv)
    raw = os.environ.get("NEEDS_JSON", "")
    try:
        needs = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"ci_success: NEEDS_JSON is not JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(needs, dict) or not needs:
        print("ci_success: NEEDS_JSON must be a non-empty object (toJSON(needs))", file=sys.stderr)
        return 2
    required = {r.strip() for r in args.require.split(",") if r.strip()}
    ok, rows = evaluate(needs, required)
    lines = ["### ci-success", "", "| job | result | verdict |", "|---|---|---|"]
    lines += [f"| `{job}` | {result} | {verdict} |" for job, result, verdict in rows]
    lines += ["", "**All required checks passed.**" if ok else "**Some jobs failed: see above.**", ""]
    text = "\n".join(lines)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    for job, result, verdict in rows:
        if verdict not in {"ok", "ok (not affected by this change)"}:
            print(f"::error title=ci-success::{job}: {result} ({verdict})", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
