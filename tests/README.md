# tests/: tests of the Airflow pipelines

[dag_factory/](dag_factory) tests [airflow/dags/dag_factory](../airflow/dags/dag_factory) and the
pipeline YAML; [pipeline_check/](pipeline_check) tests
[the command that checks a pipeline](../airflow/README.md#checking-a-pipeline). Both belong to the
[Airflow component](../airflow/README.md), which keeps its tests here.

```bash
make -C airflow airflow-venv       # once, for the tests that build DAGs
make -C airflow test-unit          # YAML validation, and DAG building when the venv exists
make -C airflow test-integration   # parse the DAGs inside the Airflow image (Docker)
```
