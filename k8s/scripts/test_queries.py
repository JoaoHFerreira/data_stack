"""The exporter's query on waiting pipelines, on the metadata database of a real Airflow.

Runs in the image of Airflow (scripts/test-queries.sh). Airflow itself makes the tables, registers the DAGs
and records the writes; only the times are moved into the past, and the runs are written as rows.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import yaml
from airflow.datasets import Dataset
from airflow.datasets.manager import dataset_manager
from airflow.models.dag import DAG, DagModel
from airflow.models.dagrun import DagRun
from airflow.models.dataset import DagScheduleDatasetReference, DatasetDagRunQueue, DatasetEvent
from airflow.utils import timezone
from airflow.utils.session import create_session
from sqlalchemy import select, text, update

NOW = timezone.utcnow()
TABLES = ("orders", "refunds")
LATE_BY = 120  # seconds that the check itself may take
# Seconds since the last table arrived. None: the pipeline has no series at all.
EXPECTED = {
    "all_written": 3 * 3600,
    "one_missing": 0,
    "nothing_written": 0,
    "good_run_since": 0,
    "failed_run_since": 3 * 3600,
    "running": 0,
    "written_again": 4 * 3600,  # both, after the good run: from when the second one arrived
    "one_written_again": 0,
    "written_often": 5 * 3600,  # from the first write that nobody used, not from the last one
    "written_before_it_waited": 0,
    "paused_never_ran": 3 * 3600,
    "paused_never_ran_one_missing": None,
    "paused_after_a_run": None,
    "has_a_time": 0,
    "has_a_time_paused": None,
}


def ago(hours: float):
    return NOW - timedelta(hours=hours)


def uri(name: str, table: str) -> str:
    """Tables of its own for each pipeline, so that one case does not write for another."""
    return f"lake://silver/{name}/{table}"


def build(name: str) -> DAG:
    schedule = "@daily" if name.startswith("has_a_time") else [Dataset(uri(name, table)) for table in TABLES]
    return DAG(name, schedule=schedule, start_date=ago(24 * 30), catchup=False)


def register(dags: list[DAG], session) -> None:
    DAG.bulk_write_to_db(dags, session=session)
    session.flush()
    session.execute(update(DagModel).values(is_paused=False, is_active=True))
    session.commit()


def write(name: str, table: str, hours: float, session) -> None:
    """What the success of a task with this outlet does."""
    event = dataset_manager.register_dataset_change(dataset=Dataset(uri(name, table)), session=session)
    event.timestamp = ago(hours)
    session.flush()


def run(name: str, state: str, hours: float, session) -> None:
    session.add(
        DagRun(
            dag_id=name,
            run_id=f"{state}-{hours}",
            run_type="manual",
            execution_date=ago(hours),
            start_date=ago(hours),
            queued_at=ago(hours),
            state=state,
        )
    )


def fill(session) -> None:
    both = lambda name, hours: [write(name, table, hours, session) for table in TABLES]  # noqa: E731
    for name in ("all_written", "good_run_since", "failed_run_since", "running", "paused_never_ran"):
        write(name, "orders", 6, session)
        write(name, "refunds", 3, session)
    write("one_missing", "orders", 3, session)
    write("paused_never_ran_one_missing", "orders", 3, session)
    run("good_run_since", "success", 2, session)
    run("failed_run_since", "failed", 2, session)
    run("running", "running", 2.5, session)
    for name in ("written_again", "one_written_again", "paused_after_a_run"):
        both(name, 8)
        run(name, "success", 7, session)
    write("written_again", "orders", 6, session)
    write("written_again", "refunds", 4, session)
    write("one_written_again", "orders", 6, session)
    both("paused_after_a_run", 6)
    both("written_often", 5)
    both("written_often", 1)
    both("written_before_it_waited", 30 * 24)


def exporter_query(file: Path, name: str) -> str:
    queries = yaml.safe_load(file.read_text())["collectors"][0]["queries"]
    return next(query["query"] for query in queries if query["query_name"] == name)


def values(query: str, column: str, session) -> dict[str, float]:
    return {row["dag_id"]: row[column] for row in session.execute(text(query)).mappings()}


def main(file: Path) -> int:
    names = list(EXPECTED)
    with create_session() as session:
        register([build(name) for name in names], session)
        # Each pipeline began to wait two weeks ago. Parsing the files again must not move that time.
        session.execute(update(DagScheduleDatasetReference).values(created_at=ago(14 * 24)))
        session.commit()
        register([build(name) for name in names], session)
        moved = [
            row.dag_id
            for row in session.scalars(select(DagScheduleDatasetReference))
            if row.created_at != ago(14 * 24)
        ]
        fill(session)
        paused = [name for name in names if "paused" in name]
        session.execute(update(DagModel).where(DagModel.dag_id.in_(paused)).values(is_paused=True))
        session.commit()

        got = values(exporter_query(file, "unused_tables"), "unused_seconds", session)
        overdue = values(exporter_query(file, "overdue"), "overdue_seconds", session)
        queued = set(session.scalars(select(DatasetDagRunQueue.target_dag_id)))
        events = len(session.scalars(select(DatasetEvent)).all())

    problems = [f"parsing again moved the time since which {name} waits" for name in moved]
    for name, expected in EXPECTED.items():
        value = got.get(name)
        if expected in (None, 0):
            same = value == expected
        else:
            same = value is not None and 0 <= value - expected < LATE_BY
        print(f"{'ok ' if same else 'BAD'} {name}: {value} (expected {expected})")
        if not same:
            problems.append(f"{name}: {value}, expected {expected}")
    # What the alerts rely on: a waiting pipeline is never "late" by time, unless a run of it hangs.
    for name in EXPECTED:
        if not name.startswith("has_a_time") and name != "running" and overdue.get(name):
            problems.append(f"overdue of {name} is {overdue[name]}")
    if not overdue.get("running"):
        problems.append("PipelineLate does not see the run of a waiting pipeline")
    # The writes are real ones: Airflow queued them for the pipelines that were switched on.
    if "all_written" not in queued or not events:
        problems.append("Airflow recorded no write")
    print("\n".join(problems) or f"exporter queries: {len(EXPECTED)} cases as expected")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
