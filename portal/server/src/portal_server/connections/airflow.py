"""Airflow: the last run of the pipeline that makes a table, and which pipelines fail or run now. Only GET.

PORTAL_AIRFLOW_URL        address of the webserver, such as http://localhost:8080. Without it, not connected.
PORTAL_AIRFLOW_USER       default `portal`: the user that airflow/jobs/portal_reader.py makes.
PORTAL_AIRFLOW_PASSWORD   its password.

A run says what Airflow did, not how old the data is: `age` belongs to the lake, and nothing here changes it.
A visit asks for the list of pipelines, the last two runs of each, and the steps of the last one, for at most
MOST pipelines and SECONDS seconds.
"""

from __future__ import annotations

import base64
import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from portal_server.connections import Additions, AwayError, Json

log = logging.getLogger("portal_server")

TIMEOUT = 3.0
"""Seconds per request."""
SECONDS = 8.0
"""Seconds for all requests of one visit, less than a page waits (LIMIT)."""
AT_ONCE = 4
MOST = 12
"""Pipelines whose runs are read in one visit. Those that make a table come first."""
PAGE = 100
"""The most that Airflow gives in one answer."""
LARGEST = 10_000_000
"""Bytes of one answer. A step brings its whole job along."""
LATE = timedelta(minutes=10)

RUNS = {"queued": "waiting", "running": "running", "success": "done", "failed": "failed"}
STEPS = {
    "failed": "failed",
    "upstream_failed": "blocked",
    "up_for_retry": "retry",
    "running": "running",
    "deferred": "running",
    "restarting": "running",
    "success": "done",
    "skipped": "skipped",
}
"""Every other state, also none at all, is a step that waits for its turn."""
WORST = ("failed", "blocked", "retry", "running", "waiting", "skipped", "done")
"""A step that Airflow splits in parts is as good as its worst part."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Another address must never get the password."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


class _Visit:
    """The requests of one visit, which share its time."""

    def __init__(self, url: str, authorization: str) -> None:
        self.url, self.authorization = url, authorization
        self.end = time.monotonic() + SECONDS
        self.opener = urllib.request.build_opener(_NoRedirect)

    def get(self, *path: str, **parameters: str | int) -> Json:
        left = self.end - time.monotonic()
        if left <= 0:
            raise AwayError("Airflow does not answer in time.")
        where = "/".join(urllib.parse.quote(part, safe="") for part in path)
        address = f"{self.url}/api/v1/{where}?{urllib.parse.urlencode(parameters)}"
        request = urllib.request.Request(address, headers={"Authorization": self.authorization})
        try:
            with self.opener.open(request, timeout=min(TIMEOUT, left)) as answer:
                content = json.loads(answer.read(LARGEST))
        except urllib.error.HTTPError as error:
            raise AwayError(_refusal(error.code)) from None
        except (OSError, http.client.HTTPException):
            raise AwayError("Airflow does not answer.") from None
        except ValueError:
            raise AwayError("The answer of Airflow cannot be read.") from None
        if not isinstance(content, dict):
            raise AwayError("The answer of Airflow cannot be read.")
        return content


def _refusal(code: int) -> str:
    if code == http.client.UNAUTHORIZED:
        return "Airflow does not accept the user of the portal."
    if code == http.client.FORBIDDEN:
        return "The user of the portal may not read the runs in Airflow."
    return f"Airflow answers with an error ({code})."


class Airflow:
    name = "airflow"

    def __init__(self, url: str, user: str, password: str) -> None:
        self.url = url.rstrip("/")
        self.password = password
        secret = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.authorization = f"Basic {secret}"

    def routes(self) -> APIRouter | None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        if not self.url:
            raise AwayError("The address of Airflow in the settings of the portal cannot be used.")
        if not self.password:
            raise AwayError("The portal has no password for Airflow.")
        visit = _Visit(self.url, self.authorization)
        listed = visit.get("dags", limit=PAGE)
        dags = {dag["dag_id"]: dag for dag in listed["dags"]}
        made = {table["id"]: table["madeBy"] for table in tables if _by_airflow(table)}
        makers = {by["pipeline"] for by in made.values()}
        asked = sorted(dags, key=lambda dag: (dag not in makers, dags[dag]["is_paused"], dag))[:MOST]
        with ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="airflow") as pool:
            answers = list(pool.map(lambda dag: _pipeline(visit, dags[dag], dag in makers), asked))
        steps = {pipeline["id"]: found for pipeline, found in answers}
        complete = listed.get("total_entries", 0) <= len(dags)
        pipelines = [pipeline for pipeline, _ in answers]
        pipelines += [_not_read(dag) for dag in dags if dag not in steps]
        pipelines += [_not_listed(dag, complete) for dag in makers if dag not in dags]
        news = {
            table_id: {"step": step}
            for table_id, by in made.items()
            if (step := steps.get(by["pipeline"], {}).get(by.get("task")))
        }
        return Additions(news, {"pipelines": sorted(pipelines, key=lambda pipeline: pipeline["id"])})


def connect(settings: Mapping[str, str], _: Path) -> Airflow | None:
    url = settings.get("PORTAL_AIRFLOW_URL", "")
    if not url:
        return None
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or "@" in parts.netloc:
        log.warning("PORTAL_AIRFLOW_URL is not used: it needs http(s), and no user or password in it")
        url = ""
    user = settings.get("PORTAL_AIRFLOW_USER") or "portal"
    return Airflow(url, user, settings.get("PORTAL_AIRFLOW_PASSWORD", ""))


def _by_airflow(table: Json) -> bool:
    return "madeBy" in table and table["madeBy"]["engine"] != "cdc"


# ------------------------------------------------------------------ one pipeline
def _pipeline(visit: _Visit, dag: Json, makes_tables: bool) -> tuple[Json, dict[str, Json]]:
    """What the page gets about it, and its steps in the last run."""
    name = dag["dag_id"]
    # The newest day first, as the alarms of the observability chart count it.
    runs = visit.get("dags", name, "dagRuns", order_by="-execution_date", limit=2)["dag_runs"]
    pipeline: Json = {"id": name, "paused": dag["is_paused"], "run": None, **_next(dag)}
    if not runs:
        return pipeline, {}
    state = RUNS.get(runs[0]["state"], "waiting")
    pipeline["run"] = {"state": state, **_times(runs[0])}
    if len(runs) > 1 and state in ("waiting", "running"):
        pipeline["before"] = RUNS.get(runs[1]["state"], "waiting")
    if not makes_tables and state == "done":
        return pipeline, {}
    answer = visit.get("dags", name, "dagRuns", runs[0]["dag_run_id"], "taskInstances", limit=PAGE)
    steps = _steps(answer["task_instances"])
    for key, wanted in (("failed", "failed"), ("retrying", "retry")):
        if names := sorted(step for step, found in steps.items() if found["state"] == wanted):
            pipeline[key] = names
    return pipeline, steps


def _next(dag: Json) -> Json:
    due = dag.get("next_dagrun_create_after")
    if dag["is_paused"] or not due:
        return {}
    late = datetime.fromisoformat(due) + LATE < datetime.now(UTC)
    return {"late" if late else "next": due}


def _times(item: Json) -> Json:
    return {"started": item.get("start_date"), "ended": item.get("end_date")}


def _steps(instances: Iterable[Json]) -> dict[str, Json]:
    steps: dict[str, Json] = {}
    for instance in instances:
        name, state = instance["task_id"], STEPS.get(instance.get("state") or "", "waiting")
        if name in steps and WORST.index(steps[name]["state"]) <= WORST.index(state):
            continue
        steps[name] = {
            "name": name,
            "state": state,
            **_times(instance),
            "tries": instance.get("try_number") or 0,
            "allowed": (instance.get("max_tries") or 0) + 1,
        }
    return steps


def _not_read(name: str) -> Json:
    return {"id": name, "paused": False, "run": None, "unknown": "The portal does not read its runs."}


def _not_listed(name: str, complete: bool) -> Json:
    why = "Airflow does not know this pipeline." if complete else "Airflow has too many pipelines to find it."
    return {"id": name, "paused": False, "run": None, "unknown": why}
