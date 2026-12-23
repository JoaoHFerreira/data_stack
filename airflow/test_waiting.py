"""`make -C airflow test-waiting`: a real scheduler, and pipelines that wait for the tables of another one.

The DAG factory is the real one, and so is the scheduler, on an empty database. Only what a pod does is
replaced: it succeeds, or fails as often as the image says (`fails:2`). It runs in the image of Airflow, or
with `.venv-airflow/bin/python airflow/test_waiting.py`.

One pipeline writes three tables: `one`; `two`, whose first try fails; `three`, which always fails.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

DAGS = Path(__file__).resolve().parent / "dags"
MOST_SECONDS = 150
QUIET_SECONDS = 8
"""How long nothing may start after the last run: the scheduler looks every second."""
PODS = """
from airflow.exceptions import AirflowException
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator

def execute(self, context, **_):
    if context["ti"].try_number <= int(self.image.split(":")[1]):
        raise AirflowException("this pod fails")

KubernetesPodOperator.execute = execute
"""


def pipeline(schedule: Any, **tables: int) -> str:
    """With one task per table, one after the other: how often it fails before it writes its table."""
    tasks: list[dict[str, Any]] = []
    for name, failures in tables.items():
        job = {"target": {"path": f"s3://lake/silver/try/{name}"}}
        task = {
            "task_id": name,
            "operator": "kubernetes_pod",
            "image": f"fails:{failures}",
            "arguments": ["--job-json", json.dumps(job)],
            "upstream": [before["task_id"] for before in tasks[-1:]],
        }
        tasks.append(task)
    retries = {"retries": 1, "retry_delay": 1}
    content = {"start_date": "2026-01-01", "schedule": schedule, "default_args": retries, "tasks": tasks}
    return json.dumps(content)


def write_files(home: Path) -> None:
    shutil.copytree(DAGS / "dag_factory", home / "dags/dag_factory")
    (home / "dags/generate_dags.py").write_text((DAGS / "generate_dags.py").read_text() + PODS)
    shutil.copy(DAGS / ".airflowignore", home / "dags")
    folder = home / "dags/domains/try"
    folder.mkdir(parents=True)
    (folder / "source.yaml").write_text(pipeline(None, one=0, two=1, three=9))
    (folder / "after_two.yaml").write_text(
        pipeline({"tables": ["silver/try/one", "silver/try/two"]}, report=0)
    )
    (folder / "after_three.yaml").write_text(
        pipeline({"tables": ["silver/try/one", "silver/try/three"]}, other=0)
    )
    (folder / "after_report.yaml").write_text(pipeline({"tables": ["silver/try/report"]}, last=0))


class Airflow:
    def __init__(self, home: Path) -> None:
        self._database = home / "airflow.db"
        self._environment = {
            **{name: value for name, value in os.environ.items() if not name.startswith("AIRFLOW")},
            # The executor starts `airflow` for each task.
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "AIRFLOW_HOME": str(home),
            "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
            "AIRFLOW__CORE__DAGS_FOLDER": str(home / "dags"),
            "AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION": "False",
            "AIRFLOW__CORE__EXECUTOR": "SequentialExecutor",
            "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN": f"sqlite:///{self._database}",
        }

    def python(self, *arguments: str) -> str:
        command = [sys.executable, "-W", "ignore", *arguments]
        done = subprocess.run(command, env=self._environment, capture_output=True, text=True, check=False)
        if done.returncode:
            sys.exit(f"{' '.join(arguments)[:80]} failed:\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}")
        return done.stdout

    def scheduler(self, log: Path) -> subprocess.Popen[bytes]:
        command = [sys.executable, "-m", "airflow", "scheduler"]
        with log.open("wb") as file:
            return subprocess.Popen(command, env=self._environment, stdout=file, stderr=file)

    def state(self) -> dict[str, Any]:
        connection = sqlite3.connect(f"file:{self._database}?mode=ro", uri=True, timeout=10)
        try:
            runs = connection.execute("SELECT dag_id, state, run_type, queued_at FROM dag_run").fetchall()
            steps = connection.execute("SELECT task_id, state, try_number, end_date FROM task_instance")
            due = connection.execute("SELECT dag_id, next_dagrun_create_after FROM dag").fetchall()
            return {"runs": runs, "steps": {step[0]: step[1:] for step in steps}, "due": dict(due)}
        finally:
            connection.close()


def wait_until_quiet(airflow: Airflow, scheduler: subprocess.Popen[bytes]) -> dict[str, Any]:
    """Until every run has ended and no other starts."""
    end = time.monotonic() + MOST_SECONDS
    quiet_since, before = time.monotonic(), None
    while time.monotonic() < end:
        if scheduler.poll() is not None:
            sys.exit("the scheduler has stopped")
        state = airflow.state()
        runs = sorted(state["runs"])
        if runs != before or any(run[1] in ("queued", "running") for run in runs):
            quiet_since, before = time.monotonic(), runs
        elif time.monotonic() - quiet_since > QUIET_SECONDS:
            return state
        time.sleep(1)
    sys.exit(f"after {MOST_SECONDS} seconds the runs have not ended: {before}")


def check(state: dict[str, Any]) -> None:
    runs, steps = {run[0]: run for run in state["runs"]}, state["steps"]
    print(json.dumps(state, indent=1))
    assert [steps[name][0] for name in ("one", "two", "three")] == ["success", "success", "failed"]
    assert steps["two"][1] > 1, "its first try had to fail"
    # Each once, and not before the second table was there, although the first one was ready long before.
    assert sorted(run[0] for run in state["runs"]) == ["try__after_report", "try__after_two", "try__source"]
    assert runs["try__after_two"][1:3] == ("success", "dataset_triggered")
    assert runs["try__after_two"][3] >= steps["two"][2] > steps["one"][2]
    assert runs["try__after_report"][1] == "success", "a pipeline can wait for one that waited itself"
    # The alarm about late runs and the portal read this: nobody knows when such a run is due.
    assert set(state["due"].values()) == {None}


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="waiting-") as folder:
        home = Path(folder)
        write_files(home)
        airflow = Airflow(home)
        airflow.python("-m", "airflow", "db", "migrate")
        airflow.python("-m", "airflow", "dags", "reserialize")
        airflow.python("-m", "airflow", "dags", "trigger", "try__source")
        scheduler = airflow.scheduler(home / "scheduler.log")
        try:
            check(wait_until_quiet(airflow, scheduler))
        except BaseException:
            for log in [home / "scheduler.log", *sorted(home.glob("logs/**/task_id=*/**/*.log"))]:
                print(f"----- {log.relative_to(home)}\n{log.read_text()[-3000:]}", file=sys.stderr)
            raise
        finally:
            scheduler.terminate()
            scheduler.wait(timeout=30)
    print("ok: a pipeline starts when all its tables are written, and never for a task that failed")


if __name__ == "__main__":
    main()
