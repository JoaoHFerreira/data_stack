"""Commands that scripts/kind-e2e.sh and demo/demo.sh run outside the cluster."""

from __future__ import annotations

import argparse

from pipeline_e2e.lake_check import check_lake
from pipeline_e2e.pipeline import required_images
from pipeline_e2e.show import show_gold, show_quality, show_quarantine

SHOW = {"show-gold": show_gold, "show-quarantine": show_quarantine, "show-quality": show_quality}


def main() -> int:
    parser = argparse.ArgumentParser(prog="pipeline-e2e")
    parser.add_argument(
        "command",
        choices=["images", "check-lake", *SHOW],
        help="images: print IMAGE COMPONENT FOLDER of each image the pipeline runs; "
        "check-lake: compare bronze, silver, quarantine and gold with the sources; "
        "show-*: print a part of the lake as tables",
    )
    command = parser.parse_args().command
    if command == "check-lake":
        return 0 if check_lake() else 1
    if command in SHOW:
        SHOW[command]()
        return 0
    for source in required_images():
        print(source.image, source.component, source.folder)
    return 0
