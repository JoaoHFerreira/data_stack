"""The orchestrator: the last run of the pipeline that makes a table, and which pipelines fail or run now.

A run says what the orchestrator did, not how old the data is: `age` belongs to the lake, and nothing here
changes it.
"""

from __future__ import annotations

from collections.abc import Sequence

from portal_server import connectors
from portal_server.connections import Additions, Json
from portal_server.connectors import Pipeline


class Orchestrator:
    kind = "orchestrator"

    def __init__(self, tool: connectors.Orchestrator) -> None:
        self.tool, self.title = tool, tool.title

    def routes(self) -> None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        made = {
            table["id"]: table["madeBy"]
            for table in tables
            if table.get("madeBy", {}).get("kind") == "orchestrator"
        }
        found = self.tool.pipelines({by["pipeline"] for by in made.values()})
        steps = {(pipeline.id, step.name): step for pipeline in found for step in pipeline.steps}
        news = {
            table_id: {"step": step.model_dump()}
            for table_id, by in made.items()
            if (step := steps.get((by["pipeline"], by.get("task", ""))))
        }
        return Additions(news, {"pipelines": [_shown(one) for one in sorted(found, key=lambda one: one.id)]})


def _shown(pipeline: Pipeline) -> Json:
    """`Pipeline` in portal/src/types.ts: only the steps that need somebody, and nothing that is not known."""
    known = pipeline.model_dump(exclude={"steps"})
    shown = {key: value for key, value in known.items() if value is not None or key == "run"}
    for key, state in (("failed", "failed"), ("retrying", "retry")):
        if names := sorted(step.name for step in pipeline.steps if step.state == state):
            shown[key] = names
    return shown
