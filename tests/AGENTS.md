# AGENTS.md: tests/

Instructions for AI coding agents. Human docs: [README.md](README.md). `tests/dag_factory/` is
part of the Airflow component: rules and gotchas are in
[airflow/AGENTS.md](../airflow/AGENTS.md).

| File in `dag_factory/` | Tests | Needs Airflow |
|---|---|---|
| `test_config.py` | reading and checking the YAML | no |
| `test_example_pipelines.py` | the pipelines of the repository: job specs, names, rules that every job follows | only to build them |
| `test_builder.py` | the DAG and its operators | yes |
| `conftest.py` | puts `airflow/dags` on the path; `domains` is a folder where a test writes its own pipelines | |

```bash
make -C airflow lint test-unit     # covers airflow/dags and tests/dag_factory
make -C airflow test-integration
```

Without the Airflow venv (`make -C airflow airflow-venv`), `test-unit` passes with the
DAG-building tests skipped: check the output.
