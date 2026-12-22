# tests/: Airflow DAG factory tests

[dag_factory/](dag_factory) tests [airflow/dags/dag_factory](../airflow/dags/dag_factory) and the
pipeline YAML. It belongs to the [Airflow component](../airflow/README.md), which keeps its tests
here.

```bash
make -C airflow airflow-venv       # once, for the tests that build DAGs
make -C airflow test-unit          # YAML validation, and DAG building when the venv exists
make -C airflow test-integration   # parse the DAGs inside the Airflow image (Docker)
```
