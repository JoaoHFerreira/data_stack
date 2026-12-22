"""DuckDB loads an extension only when both are built for the same version."""

from importlib.metadata import version

import pytest

from duckdb_bronze.extensions import REQUIRED


@pytest.mark.parametrize("extension", REQUIRED)
def test_extension_package_is_the_duckdb_version(extension):
    package = "duckdb-extension-" + extension.replace("_", "-")
    assert version(package) == version("duckdb"), (
        f"{package} and duckdb differ: uv.lock must hold one version of both (pyproject.toml)"
    )
