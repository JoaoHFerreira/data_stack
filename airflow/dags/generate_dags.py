"""The only DAG file Airflow parses.

It turns every pipeline in domains/<domain>/<pipeline>.yaml into a DAG named
"<domain>__<pipeline>". To add or change a pipeline, edit YAML; this file and the
dag_factory package do not change. See airflow/README.md.
"""

from pathlib import Path

from dag_factory.builder import build_all

DOMAINS_DIR = Path(__file__).parent / "domains"

for _dag_id, _dag in build_all(DOMAINS_DIR).items():
    globals()[_dag_id] = _dag
