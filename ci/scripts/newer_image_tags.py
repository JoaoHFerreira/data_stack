#!/usr/bin/env python3
"""List newer tags of the chart images that Dependabot cannot compare.

Usage:
    newer_image_tags.py [--root .]

Dependabot updates the images of k8s/charts/*/values.yaml, but not a tag such as
`RELEASE.2026-08-04T00-00-00Z` (MinIO): that is no version number for it, so it never proposes one
and says nothing. This asks Docker Hub for the tags of those images. It changes nothing.

Stdlib only: it reads the images as the charts write them, `{repository: ..., tag: ...}` on one
line. ci/tests/test_chart_images.py fails when a date tag is written in a way this misses.

Exit codes: 0 up to date, 1 newer tags found, 2 Docker Hub or the charts could not be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

DATE_TAG = re.compile(r"RELEASE\.\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ")
IMAGE = re.compile(rf"""repository:\s*([\w./-]+),\s*tag:\s*["']?({DATE_TAG.pattern})(?![\w.-])""")
TAGS_URL = "https://hub.docker.com/v2/repositories/{repository}/tags?page_size=100&name=RELEASE"
# As Dependabot's cooldown: a release that was published a moment ago is not offered yet.
COOLDOWN = timedelta(days=7)

Fetch = Callable[[str], dict]


def chart_images(root: Path) -> list[tuple[str, str, str]]:
    """(values file, repository, tag) of every image with a date tag."""
    found = []
    for file in sorted(root.glob("k8s/charts/*/values.yaml")):
        for line in file.read_text().splitlines():
            if not line.lstrip().startswith("#"):
                found += [(file.relative_to(root).as_posix(), *match) for match in IMAGE.findall(line)]
    return found


def fetch_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def release_tags(repository: str, fetch: Fetch, now: datetime) -> list[str]:
    """The date tags that are older than the cooldown; the names sort by date."""
    url, tags = TAGS_URL.format(repository=repository), []
    while url:
        page = fetch(url)
        for tag in page["results"]:
            pushed = datetime.fromisoformat(tag["tag_last_pushed"])
            if DATE_TAG.fullmatch(tag["name"]) and now - pushed >= COOLDOWN:
                tags.append(tag["name"])
        url = page["next"]
    if not tags:
        # Never "up to date" because the answer was empty.
        raise RuntimeError(f"Docker Hub lists no release tag of {repository}")
    return tags


def newer(root: Path, fetch: Fetch, now: datetime) -> list[str]:
    images = chart_images(root)
    if not images:
        raise RuntimeError(f"no chart under {root} has an image with a date tag: remove this check")
    lines = []
    for file, repository, tag in images:
        latest = max(release_tags(repository, fetch, now))
        if latest > tag:
            lines.append(f"{file}: {repository}:{tag} has a newer tag, {latest}")
    return lines


def main(argv: list[str] | None = None, fetch: Fetch = fetch_json) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    root = parser.parse_args(argv).root
    try:
        lines = newer(root, fetch, datetime.now(UTC))
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        print(f"could not check the images: {error}", file=sys.stderr)
        return 2
    if not lines:
        print("no newer tag")
        return 0
    print("\n".join(lines))
    print("To upgrade, replace the old tag everywhere it is written (git grep), in one pull request.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
