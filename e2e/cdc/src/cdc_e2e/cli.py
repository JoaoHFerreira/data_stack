"""Command that scripts/kind-cdc-e2e.sh runs outside the cluster."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from cdc_e2e.scenario import CdcScenario, ScenarioError
from cdc_e2e.silver import Silver
from cdc_e2e.sources import connect_sources
from cdc_e2e.tables import load_captured_tables


def main() -> int:
    parser = argparse.ArgumentParser(prog="cdc-e2e", description="Change the sources and compare silver.")
    parser.add_argument("jobs", type=Path, help="YAML of the ConfigMap cdc-applier-jobs")
    parser.add_argument(
        "--timeout", type=float, default=300, help="seconds silver may take, per step and table"
    )
    arguments = parser.parse_args()
    scenario = CdcScenario(
        load_captured_tables(arguments.jobs), connect_sources(os.environ), Silver(), arguments.timeout
    )
    try:
        scenario.run()
    except ScenarioError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    return 0


def run() -> None:
    """Console entry point. Ends with os._exit, like cdc-applier: the native threads of deltalake
    can block the interpreter's shutdown forever after the work is done."""
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
