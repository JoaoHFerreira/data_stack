"""Runs the real cdc-applier on messages from stdin, where it would read them from Kafka.

    python brokerless_applier.py --job-json '...' [--vacuum-hours N] < messages.json

Stdin holds a list of batches; a message has `topic`, `offset`, `key`, `value` (null: a tombstone) and
perhaps `partition`. Everything after Kafka (events, change log, Delta table, checkpoints) is the
applier's own code. Runs in the environment of cdc/applier.
"""

from __future__ import annotations

import argparse
import json
import sys

from cdc_applier.config import load_job
from cdc_applier.runner import Applier


class Message:
    def __init__(self, content):
        self._content = content

    def topic(self):
        return self._content["topic"]

    def partition(self):
        return self._content.get("partition", 0)

    def offset(self):
        return self._content["offset"]

    def timestamp(self):
        return 1, 1_700_000_000_000

    def key(self):
        return json.dumps(self._content["key"], ensure_ascii=False).encode()

    def value(self):
        value = self._content["value"]
        return None if value is None else json.dumps(value, ensure_ascii=False).encode()


class Consumer:
    def commit(self, offsets, asynchronous):
        """The offsets that the applier needs are in the Delta table."""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-json", required=True)
    parser.add_argument("--vacuum-hours", type=int, default=168)
    options = parser.parse_args()
    applier = Applier(load_job(text=options.job_json), once=True)
    applier.consumer = Consumer()
    for batch in json.load(sys.stdin):
        applier._flush([Message(content) for content in batch])
    for state in applier.tables.values():
        if state.sink.delta_table is not None:
            state.sink.maintain("compact", 128, state.key_columns, options.vacuum_hours)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
