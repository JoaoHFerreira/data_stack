"""DuckDB bronze processor: database table or query -> Parquet in the lake.

Implements ``processors/BRONZE_JOB_SPEC.md`` (v1). Entry point: :func:`duckdb_bronze.cli.main`.
"""

from importlib.metadata import PackageNotFoundError, version

ENGINE = "duckdb"
LAYER = "bronze"

try:
    __version__ = version("duckdb-bronze")
except PackageNotFoundError:  # running from a source checkout without installing
    __version__ = "0.0.0"
