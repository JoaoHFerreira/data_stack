"""The names that a pipeline may use, read from the files that define them.

Nothing here lists a name itself. A file that no longer has what is read from it is a :class:`SetupError`:
the check would otherwise accept everything, or refuse everything.
"""

from __future__ import annotations

import re
import tomllib
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml

COMPONENTS = "ci/components.toml"
RUNTIME_VALUES = "k8s/charts/pipeline-runtime/values.yaml"
AIRFLOW_VALUES = "k8s/charts/airflow/values.yaml"
APPLIER_VALUES = "k8s/charts/cdc-applier/values.yaml"
_TABLE = re.compile(r"s3://[^/]+/(\w+/\w+/\w+)/?")


class SetupError(Exception):
    """The check itself cannot run. The message names the file."""


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.domains = root / "airflow/dags/domains"

    @cached_property
    def images(self) -> list[str]:
        """The images that CI builds and publishes."""
        components = tomllib.loads(self._read(COMPONENTS)).get("components", {})
        return self._found([name for item in components.values() for name in item["images"]], COMPONENTS)

    @cached_property
    def service_accounts(self) -> dict[str, str]:
        """Service account -> namespace."""
        accounts = self._values(RUNTIME_VALUES, "serviceAccounts")
        return {name: account["namespace"] for name, account in accounts.items()}

    @cached_property
    def pod_namespaces(self) -> list[str]:
        """Where Airflow may start a pod."""
        return self._values(RUNTIME_VALUES, "rbac", "namespaces")

    @cached_property
    def default_namespace(self) -> str:
        return self._values(AIRFLOW_VALUES, "runtime", "podNamespace")

    @cached_property
    def live_tables(self) -> set[str]:
        """The tables that CDC writes, such as ``silver/sales/orders``."""
        jobs = self._values(APPLIER_VALUES, "jobs").values()
        paths = [table["target"]["path"] for job in jobs for table in job["spec"]["tables"]]
        return {match[1] for path in paths if (match := _TABLE.fullmatch(path))}

    def _values(self, path: str, *keys: str) -> Any:
        value = yaml.safe_load(self._read(path))
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return self._found(value, path)

    def _read(self, path: str) -> str:
        try:
            return (self.root / path).read_text(encoding="utf-8")
        except OSError as exc:
            raise SetupError(f"cannot read {path}: {exc.strerror}") from None

    @staticmethod
    def _found(names: Any, path: str) -> Any:
        if not names:
            raise SetupError(f"{path} no longer has the names that this check reads there")
        return names
