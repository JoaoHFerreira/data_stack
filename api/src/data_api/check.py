"""check-apis [--since COMMIT]: the mistakes in analytics/apis, one line each.

With --since it also says what an application would lose that uses the APIs of that commit.
Exit codes: 0 no mistake, 1 mistakes, 2 it cannot be checked.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from portal_server.api_checks import read_apis

from data_api.promise import CompareError, broken, of_commit, of_files

ROOT = Path(__file__).resolve().parents[3]


def main(arguments: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(prog="check-apis")
    parser.add_argument("--since", metavar="COMMIT", help="compare with it, such as origin/main")
    since = parser.parse_args(arguments).since
    today = datetime.now(UTC).date()
    apis, mistakes = read_apis(root, today)
    # A file with a mistake has no form that could be compared.
    compared = f", compared with {since}" if since and not mistakes else ""
    if compared:
        try:
            mistakes = list(broken(of_commit(root, since, today), of_files(root, today), today))
        except CompareError as error:
            print(f"check-apis: cannot compare with {since}: {error}", file=sys.stderr)
            return 2
    if not apis and not mistakes:
        print("check-apis: there is no API in analytics/apis", file=sys.stderr)
        return 2
    stopped = [
        f"{name} is stopped: {api.file.stopped}"
        for name, api in apis.items()
        if api.file.stopped and api.file.alive(today)
    ]
    result = f"check-apis: {len(mistakes)} mistake(s) in {len(apis)} API(s){compared}"
    print(*mistakes, *stopped, result, sep="\n")
    return 1 if mistakes else 0


if __name__ == "__main__":
    sys.exit(main())
