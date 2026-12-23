"""Commands that scripts/kind-e2e.sh and demo/demo.sh run outside the cluster."""

from __future__ import annotations

import argparse
import os

from pipeline_e2e.lake_check import check_lake
from pipeline_e2e.metabase_check import check_metabase
from pipeline_e2e.pipeline import required_images
from pipeline_e2e.portal_check import check_portal
from pipeline_e2e.portal_rights import make_metabase_key
from pipeline_e2e.show import show_gold, show_quality, show_quarantine
from pipeline_e2e.trino_check import check_trino

CHECKS = {
    "check-lake": check_lake,
    "check-trino": check_trino,
    "check-metabase": check_metabase,
    "check-portal": check_portal,
}
SHOW = {"show-gold": show_gold, "show-quarantine": show_quarantine, "show-quality": show_quality}


def main() -> int:
    parser = argparse.ArgumentParser(prog="pipeline-e2e")
    parser.add_argument(
        "command",
        choices=["images", "metabase-key", *CHECKS, *SHOW],
        help="images: print IMAGE COMPONENT FOLDER of each image the pipeline runs; "
        "check-lake: compare bronze, silver, quarantine and gold with the sources; "
        "check-trino: the same for gold, asked in SQL; "
        "check-metabase: the numbers of the dashboard; "
        "check-portal: what the data portal shows, and what its keys must not do; "
        "metabase-key: make the key with which the portal reads Metabase, and print it; "
        "show-*: print a part of the lake as tables",
    )
    command = parser.parse_args().command
    if command in CHECKS:
        return 0 if CHECKS[command]() else 1
    if command == "metabase-key":
        print(make_metabase_key(os.environ))
        return 0
    if command in SHOW:
        SHOW[command]()
        return 0
    for source in required_images():
        print(source.image, source.component, source.folder)
    return 0
