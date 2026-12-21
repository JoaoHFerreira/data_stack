"""spark-bronze: extract PostgreSQL/MySQL tables or queries to Parquet with PySpark.

Implements the bronze job spec v1 (``processors/BRONZE_JOB_SPEC.md``). Entry point:
:func:`spark_bronze.cli.entrypoint` (``spark-bronze`` / ``python -m spark_bronze``).
"""

__version__ = "1.0.0"
