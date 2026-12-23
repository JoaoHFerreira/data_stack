"""Airflow, an orchestrator: its pipelines, their last run and the steps of it. Only GET.

PORTAL_AIRFLOW_URL        address of the webserver, such as http://localhost:8080. Without it, not connected.
PORTAL_AIRFLOW_USER       default `portal`: the user that airflow/jobs/portal_reader.py makes.
PORTAL_AIRFLOW_PASSWORD   its password.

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
from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from portal_server.connectors import AwayError, Pipeline, Run, RunState, Step, StepState

Json = dict[str, Any]

log = logging.getLogger("portal_server")

TIMEOUT = 3.0
"""Seconds per request."""
SECONDS = 8.0
"""Seconds for all requests of one visit, less than a page waits (LIMIT)."""
AT_ONCE = 4
MOST = 12
"""Pipelines whose runs are read in one visit. Those that somebody asks for come first."""
PAGE = 100
"""The most that Airflow gives in one answer."""
LARGEST = 10_000_000
"""Bytes of one answer. A step brings its whole job along."""
LATE = timedelta(minutes=10)

RUNS: dict[str, RunState] = {"queued": "waiting", "running": "running", "success": "done", "failed": "failed"}
STEPS: dict[str, StepState] = {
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
    title = "Airflow"

    def __init__(self, url: str, user: str, password: str) -> None:
        self.url = url.rstrip("/")
        self.password = password
        secret = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.authorization = f"Basic {secret}"

    def pipelines(self, first: Collection[str]) -> list[Pipeline]:
        if not self.url:
            raise AwayError("The address of Airflow in the settings of the portal cannot be used.")
        if not self.password:
            raise AwayError("The portal has no password for Airflow.")
        visit = _Visit(self.url, self.authorization)
        listed = visit.get("dags", limit=PAGE)
        dags = {dag["dag_id"]: dag for dag in listed["dags"]}
        asked = sorted(dags, key=lambda dag: (dag not in first, dags[dag]["is_paused"], dag))[:MOST]
        with ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="airflow") as pool:
            found = list(pool.map(lambda dag: _pipeline(visit, dags[dag], dag in first), asked))
        complete = listed.get("total_entries", 0) <= len(dags)
        found += [_unknown(dag, "The portal does not read its runs.") for dag in dags if dag not in asked]
        why = "does not know this pipeline" if complete else "has too many pipelines to find it"
        return found + [_unknown(dag, f"Airflow {why}.") for dag in first if dag not in dags]


def connect(settings: Mapping[str, str]) -> Airflow | None:
    url = settings.get("PORTAL_AIRFLOW_URL", "")
    if not url:
        return None
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or "@" in parts.netloc:
        log.warning("PORTAL_AIRFLOW_URL is not used: it needs http(s), and no user or password in it")
        url = ""
    user = settings.get("PORTAL_AIRFLOW_USER") or "portal"
    return Airflow(url, user, settings.get("PORTAL_AIRFLOW_PASSWORD", ""))


def _pipeline(visit: _Visit, dag: Json, all_steps: bool) -> Pipeline:
    """With the steps of the last run. Of a run that went well only `all_steps` asks for them."""
    name = dag["dag_id"]
    # The newest day first, as the alarms of the observability chart count it.
    runs = visit.get("dags", name, "dagRuns", order_by="-execution_date", limit=2)["dag_runs"]
    known = {"id": name, "paused": dag["is_paused"], **_next(dag)}
    if not runs:
        return Pipeline(**known)
    state = RUNS.get(runs[0]["state"], "waiting")
    known["run"] = Run(state=state, **_times(runs[0]))
    if len(runs) > 1 and state in ("waiting", "running"):
        known["before"] = RUNS.get(runs[1]["state"], "waiting")
    if not all_steps and state == "done":
        return Pipeline(**known)
    answer = visit.get("dags", name, "dagRuns", runs[0]["dag_run_id"], "taskInstances", limit=PAGE)
    return Pipeline(**known, steps=_steps(answer["task_instances"]))


def _next(dag: Json) -> Json:
    due = dag.get("next_dagrun_create_after")
    if dag["is_paused"] or not due:
        return {}
    late = datetime.fromisoformat(due) + LATE < datetime.now(UTC)
    return {"late" if late else "next": due}


def _times(item: Json) -> Json:
    return {"started": item.get("start_date"), "ended": item.get("end_date")}


def _steps(instances: Iterable[Json]) -> tuple[Step, ...]:
    steps: dict[str, Step] = {}
    for instance in instances:
        name, state = instance["task_id"], STEPS.get(instance.get("state") or "", "waiting")
        if name in steps and WORST.index(steps[name].state) <= WORST.index(state):
            continue
        steps[name] = Step(
            name=name,
            state=state,
            **_times(instance),
            tries=instance.get("try_number") or 0,
            allowed=(instance.get("max_tries") or 0) + 1,
        )
    return tuple(steps.values())


def _unknown(name: str, why: str) -> Pipeline:
    return Pipeline(id=name, unknown=why)
