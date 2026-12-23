"""The dataviz tool: the link to each dashboard that reads a table.

Which dashboards read a table comes from the files (dashboards.py), so it shows without the tool. The tool
only gives the link. A dashboard that it does not have gets none: a link is never made up.
"""

from __future__ import annotations

from collections.abc import Sequence

from portal_server import connectors
from portal_server.connections import Additions, Json


class Dataviz:
    kind = "dataviz"

    def __init__(self, tool: connectors.Dataviz) -> None:
        self.tool, self.title = tool, tool.title

    def routes(self) -> None:
        return None

    def read(self, tables: Sequence[Json]) -> Additions:
        used = {table["id"]: table["dashboards"] for table in tables if table.get("dashboards")}
        links = self.tool.links({dashboard["name"] for listed in used.values() for dashboard in listed})
        return Additions(
            {
                table_id: {"dashboards": [{**item, "link": links[item["name"]]} for item in listed]}
                for table_id, listed in used.items()
            }
        )
