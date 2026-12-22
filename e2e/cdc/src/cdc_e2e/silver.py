"""The Delta tables that cdc-applier writes."""

from __future__ import annotations

from typing import Any

from deltalake import DeltaTable
from deltalake.exceptions import TableNotFoundError

from cdc_e2e.tables import CapturedTable


class Silver:
    """Reads silver as of now. The S3 endpoint and keys come from the AWS_* variables."""

    def live_rows(self, table: CapturedTable) -> list[dict[str, Any]]:
        return [row for row in self._read(table) if not row.get("_deleted")]

    def soft_deleted_rows(self, table: CapturedTable) -> list[dict[str, Any]]:
        return [row for row in self._read(table) if row.get("_deleted")]

    @staticmethod
    def _read(table: CapturedTable) -> list[dict[str, Any]]:
        try:
            delta = DeltaTable(table.silver_path)
        except TableNotFoundError:
            return []
        return delta.to_pyarrow_dataset().to_table().to_pylist()
