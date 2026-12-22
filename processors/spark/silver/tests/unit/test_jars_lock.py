"""jars.lock pins the Hadoop that the installed pyspark bundles (no JVM, no network)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pyspark

ROOT = Path(__file__).resolve().parents[2]


def load_fetch_jars():
    spec = importlib.util.spec_from_file_location("fetch_jars", ROOT / "scripts" / "fetch_jars.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fetch_jars"] = module  # dataclasses look the module up
    spec.loader.exec_module(module)
    return module


def test_hadoop_aws_matches_the_hadoop_bundled_with_pyspark():
    fetch_jars = load_fetch_jars()
    jars = Path(pyspark.__file__).parent / "jars"
    bundled = {
        p.name.removeprefix("hadoop-client-api-").removesuffix(".jar")
        for p in jars.glob("hadoop-client-api-*.jar")
    }
    hadoop_aws = next(a for a in fetch_jars.read_lock(ROOT / "jars.lock") if a.name == "hadoop-aws")
    assert bundled == {hadoop_aws.version}, (
        f"jars.lock pins hadoop-aws {hadoop_aws.version}, but pyspark {pyspark.__version__} bundles "
        f"Hadoop {', '.join(sorted(bundled)) or '(no hadoop-client-api jar)'}: set hadoop-aws in "
        "jars.lock to the bundled version and refresh its sha256"
    )
