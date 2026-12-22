"""Commands scripts/kind-e2e.sh runs outside the cluster."""

from __future__ import annotations

import argparse

from pipeline_e2e.lake_check import check_lake
from pipeline_e2e.metabase_check import check_metabase
from pipeline_e2e.pipeline import required_images
from pipeline_e2e.trino_check import check_trino

CHECKS = {"check-lake": check_lake, "check-trino": check_trino, "check-metabase": check_metabase}


def main() -> int:
    parser = argparse.ArgumentParser(prog="pipeline-e2e")
    parser.add_argument(
        "command",
        choices=["images", *CHECKS],
        help="images: print IMAGE COMPONENT FOLDER of each image the pipeline runs; "
        "check-lake: compare bronze, silver and gold with the sources; "
        "check-trino: the same for gold, asked in SQL; "
        "check-metabase: the numbers of the dashboard",
    )
    command = parser.parse_args().command
    if command in CHECKS:
        return 0 if CHECKS[command]() else 1
    for source in required_images():
        print(source.image, source.component, source.folder)
    return 0
