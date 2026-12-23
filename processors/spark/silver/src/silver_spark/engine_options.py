"""``engine_options.spark``: the settings that only this engine understands.

Nothing here may import Spark: airflow/pipeline_check reads these rules on machines without it.
"""

from .spec import options_validator

ENGINE = "spark"
OPTIONS = options_validator(
    {
        "cores": ("int", None),
        "driver_memory": ("str", "1g"),
        "shuffle_partitions": ("int", None),
        "output_files": ("int", None),
        "max_rows_per_file": ("int", None),
        "conf": ("map", {}),
    }
)
