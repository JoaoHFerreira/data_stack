#!/usr/bin/env python3
"""Download the JVM jars listed in ``jars.lock`` from Maven Central and verify them.

Used by the Dockerfile (to bake the jars into the image) and by ``make jars`` (for local
tests). Only the standard library is used, so it runs before any dependency is installed.

``jars.lock`` holds one jar per line: ``group:artifact:version sha256``. Blank lines and
``#`` comments are ignored. A jar already present with the right checksum is not
downloaded again.

    python3 scripts/fetch_jars.py --lock jars.lock --dest /opt/spark-bronze/jars
    python3 scripts/fetch_jars.py --lock jars.lock --print-sha256   # to update the lock file

Maven Central limits how often one address may download, and CI runners share addresses. When it
refuses, Google's mirror of Maven Central is tried. The mirror needs no trust: every jar must match
the sha256 of the lock file. It is not used with ``--print-sha256``, which writes those checksums,
nor with another ``--repository``.

The download honours HTTPS_PROXY and SSL_CERT_FILE like any urllib client.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

_COORDINATE_PARTS = len(("group", "artifact", "version"))
_FIELDS_WITH_HASH = len(("coordinates", "sha256"))

DEFAULT_REPOSITORY = "https://repo1.maven.org/maven2"
MIRROR = "https://maven-central.storage-download.googleapis.com/maven2"
CHUNK = 1 << 20
MAX_ATTEMPTS = 5
FIRST_DELAY_SECONDS = 5
MAX_DELAY_SECONDS = 120


@dataclass(frozen=True)
class Artifact:
    group: str
    name: str
    version: str
    sha256: str | None

    @property
    def file_name(self) -> str:
        return f"{self.name}-{self.version}.jar"

    def url(self, repository: str) -> str:
        return f"{repository}/{self.group.replace('.', '/')}/{self.name}/{self.version}/{self.file_name}"


def read_lock(path: Path) -> list[Artifact]:
    artifacts = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        coordinates = parts[0].split(":")
        if len(coordinates) != _COORDINATE_PARTS or len(parts) > _FIELDS_WITH_HASH:
            raise SystemExit(f"{path}:{number}: expected 'group:artifact:version sha256', got {raw!r}")
        artifacts.append(Artifact(*coordinates, sha256=parts[1] if len(parts) == _FIELDS_WITH_HASH else None))
    return artifacts


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, destination: Path) -> None:
    context = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        partial = Path(staging) / destination.name
        with (
            urllib.request.urlopen(url, context=context, timeout=120) as response,
            partial.open("wb") as handle,
        ):
            while chunk := response.read(CHUNK):
                handle.write(chunk)
        partial.chmod(0o644)  # whatever the umask: the image runs as another user
        partial.replace(destination)


def is_transient(error: OSError) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code == HTTPStatus.TOO_MANY_REQUESTS or error.code >= HTTPStatus.INTERNAL_SERVER_ERROR
    return True


def retry_delay(error: OSError, attempt: int) -> int:
    requested = error.headers.get("Retry-After", "") if isinstance(error, urllib.error.HTTPError) else ""
    delay = int(requested) if requested.isdecimal() else FIRST_DELAY_SECONDS * 2 ** (attempt - 1)
    return min(delay, MAX_DELAY_SECONDS)


def try_mirror(url: str | None, destination: Path) -> bool:
    """True if the mirror gave a file. False if it failed, or if there is no mirror."""
    if url is None:
        return False
    print(f"mirror  {url}", file=sys.stderr)
    try:
        download(url, destination)
    except OSError as error:
        print(f"mirror  failed ({error})", file=sys.stderr)
        return False
    return True


def download_with_retries(url: str, destination: Path, mirror_url: str | None = None) -> None:
    """Retries transient errors such as HTTP 429; before each wait, tries the mirror if there is one."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            download(url, destination)
        except OSError as error:
            if not is_transient(error):
                raise
            if try_mirror(mirror_url, destination):
                return
            if attempt == MAX_ATTEMPTS:
                raise
            delay = retry_delay(error, attempt)
            print(f"retry   {url} in {delay}s ({error})", file=sys.stderr)
            time.sleep(delay)
        else:
            return


def fetch(artifact: Artifact, dest: Path, repository: str) -> Path:
    target = dest / artifact.file_name
    if target.exists() and artifact.sha256 and sha256_of(target) == artifact.sha256:
        print(f"ok      {artifact.file_name}", file=sys.stderr)
        return target
    print(f"fetch   {artifact.url(repository)}", file=sys.stderr)
    mirror_url = artifact.url(MIRROR) if artifact.sha256 and repository == DEFAULT_REPOSITORY else None
    download_with_retries(artifact.url(repository), target, mirror_url)
    actual = sha256_of(target)
    # Maven Central can also refuse with a page served in place of the file
    if artifact.sha256 != actual and try_mirror(mirror_url, target):
        actual = sha256_of(target)
    if artifact.sha256 and actual != artifact.sha256:
        target.unlink()
        raise SystemExit(
            f"checksum mismatch for {artifact.file_name}: expected {artifact.sha256}, got {actual}"
        )
    return target


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--lock", type=Path, required=True, help="path to jars.lock")
    parser.add_argument("--dest", type=Path, help="directory to download the jars into")
    parser.add_argument("--repository", default=os.environ.get("MAVEN_REPOSITORY", DEFAULT_REPOSITORY))
    parser.add_argument(
        "--print-sha256", action="store_true", help="download and print lock lines with checksums"
    )
    args = parser.parse_args()

    artifacts = read_lock(args.lock)
    if not args.print_sha256:
        missing = [a.file_name for a in artifacts if not a.sha256]
        if missing:
            raise SystemExit(f"{args.lock}: no sha256 for {', '.join(missing)} (run with --print-sha256)")
    dest = args.dest or Path(tempfile.mkdtemp(prefix="jars-"))
    dest.mkdir(parents=True, exist_ok=True)
    for artifact in artifacts:
        path = fetch(artifact, dest, args.repository.rstrip("/"))
        if args.print_sha256:
            print(f"{artifact.group}:{artifact.name}:{artifact.version} {sha256_of(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
