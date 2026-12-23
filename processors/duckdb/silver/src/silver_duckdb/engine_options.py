"""``engine_options.duckdb``: the settings that only this engine understands.

Nothing here may import DuckDB: airflow/pipeline_check reads these rules on machines without it.
"""

from .spec import options_validator

ENGINE = "duckdb"
OPTIONS = options_validator(
    {
        "threads": ("int", None),
        "memory_limit": ("str", None),
        "temp_directory": ("str", None),
        "max_rows_per_file": ("int", None),
        "row_group_size": ("int", None),
    }
)
