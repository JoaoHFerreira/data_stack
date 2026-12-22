# AGENTS.md: tests/

Instructions for AI coding agents. Human docs: [README.md](README.md). `tests/dag_factory/` is
part of the Airflow component: rules and gotchas are in
[airflow/AGENTS.md](../airflow/AGENTS.md).

```bash
make -C airflow lint test-unit     # covers airflow/dags and tests/dag_factory
make -C airflow test-integration
```

Without the Airflow venv (`make -C airflow airflow-venv`), `test-unit` passes with the
DAG-building tests skipped: check the output.
