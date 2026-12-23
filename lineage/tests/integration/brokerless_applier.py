"""Runs the real cdc-applier on messages from stdin, where it would read them from Kafka.

    python brokerless_applier.py --job-json '...' < messages.json

Stdin holds a list of batches; a message has `topic`, `offset`, `key` and `value`. Everything after
Kafka (events, change log, Delta table, checkpoints) is the applier's own code. Runs in the
environment of cdc/applier.
"""

from __future__ import annotations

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
        return 0

    def offset(self):
        return self._content["offset"]

    def timestamp(self):
        return 1, 1_700_000_000_000

    def key(self):
        return json.dumps(self._content["key"]).encode()

    def value(self):
        return json.dumps(self._content["value"]).encode()


class Consumer:
    def commit(self, offsets, asynchronous):
        """The offsets that the applier needs are in the Delta table."""


def main() -> int:
    applier = Applier(load_job(text=sys.argv[2]), once=True)
    applier.consumer = Consumer()
    for batch in json.load(sys.stdin):
        applier._flush([Message(content) for content in batch])
    for state in applier.tables.values():
        if state.sink.delta_table is not None:
            state.sink.maintain("compact", 128, state.key_columns, 168)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
