"""Commands scripts/kind-e2e.sh runs outside the cluster."""

from __future__ import annotations

import argparse

from pipeline_e2e.lake_check import check_lake
from pipeline_e2e.pipeline import required_images


def main() -> int:
    parser = argparse.ArgumentParser(prog="pipeline-e2e")
    parser.add_argument(
        "command",
        choices=["images", "check-lake"],
        help="images: print IMAGE COMPONENT FOLDER of each image the pipeline runs; "
        "check-lake: compare bronze, silver and gold with the sources",
    )
    if parser.parse_args().command == "check-lake":
        return 0 if check_lake() else 1
    for source in required_images():
        print(source.image, source.component, source.folder)
    return 0
