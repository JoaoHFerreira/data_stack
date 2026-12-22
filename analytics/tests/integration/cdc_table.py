"""Applies one change to a Delta table with the sink of cdc-applier, as a new column in the source would.

    python cdc_table.py TABLE_FOLDER [--checkpoint] COLUMN...

Runs in the environment of cdc/applier. The messages come from the helper of its own unit tests.
"""

import datetime as dt
import sys
from pathlib import Path

APPLIER = Path(__file__).resolve().parents[3] / "cdc/applier"
sys.path.insert(0, str(APPLIER / "tests/unit"))

from cdc_applier.batch import prepare  # noqa: E402
from cdc_applier.config import EngineOptions, TableConfig  # noqa: E402
from cdc_applier.sink import DeltaSink  # noqa: E402
from conftest import Factory  # noqa: E402


def main() -> None:
    folder, *columns = [argument for argument in sys.argv[1:] if argument != "--checkpoint"]
    fields = [{"type": "int32", "optional": False, "field": "id"}]
    fields += [{"type": "string", "optional": True, "field": name} for name in columns]
    table = TableConfig(name="t", topic="cdc.t", path=folder, delete_mode="hard")
    sink = DeltaSink(table, folder, {}, EngineOptions(), position_guard=True)
    messages = Factory(fields=fields)
    messages.offset = (sink.version() or 0) + 1  # after the ones that the table has
    record = messages.record("c", messages.offset, dict.fromkeys(columns, "x"), pos=messages.offset)
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    sink.apply(prepare(messages.events([record]), "postgres", ("id",), "hard", now), {0: record["offset"]})
    if "--checkpoint" in sys.argv:
        sink.delta_table.create_checkpoint()


if __name__ == "__main__":
    main()
