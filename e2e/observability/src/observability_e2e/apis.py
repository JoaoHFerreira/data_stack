"""The HTTP APIs of Prometheus, Alertmanager and Grafana: what a person would see in their pages."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

TIMEOUT_SECONDS = 30
# The addresses are port-forwards on this machine: never through the proxy of the environment.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class JsonApi:
    def __init__(self, url: str, user: str = "", password: str = "") -> None:
        self._url = url.rstrip("/")
        self._headers = {"Content-Type": "application/json"}
        if user:
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            self._headers["Authorization"] = f"Basic {token}"

    def get(self, path: str, **parameters: str) -> Any:
        query = f"?{urllib.parse.urlencode(parameters)}" if parameters else ""
        return self._send(urllib.request.Request(f"{self._url}{path}{query}", headers=self._headers))

    def post(self, path: str, body: dict[str, Any]) -> Any:
        content = json.dumps(body).encode()
        return self._send(urllib.request.Request(f"{self._url}{path}", content, self._headers))

    @staticmethod
    def _send(request: urllib.request.Request) -> Any:
        try:
            with OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # The reason is in the body: "400 Bad Request" alone helps nobody.
            raise OSError(f"HTTP {error.code} from {request.full_url}: {error.read(500)!r}") from error


class Prometheus:
    def __init__(self, api: JsonApi) -> None:
        self._api = api

    def targets(self) -> list[dict[str, Any]]:
        return self._api.get("/api/v1/targets", state="active")["data"]["activeTargets"]

    def rule_groups(self) -> list[dict[str, Any]]:
        return self._api.get("/api/v1/rules", type="alert")["data"]["groups"]

    def query(self, expression: str) -> list[dict[str, Any]]:
        return self._api.get("/api/v1/query", query=expression)["data"]["result"]

    def parse(self, expression: str) -> dict[str, Any]:
        """The syntax tree of an expression."""
        return self._api.get("/api/v1/parse_query", query=expression)["data"]


class Alertmanager:
    def __init__(self, api: JsonApi, path: str = "") -> None:
        self._api = api
        self._path = path

    def alerts(self) -> list[dict[str, Any]]:
        return self._api.get(f"{self._path}/api/v2/alerts", active="true")


class Grafana:
    def __init__(self, api: JsonApi) -> None:
        self._api = api

    def alertmanager(self) -> Alertmanager:
        """Alertmanager as the alert pages of Grafana read it, through the data source of the chart."""
        return Alertmanager(self._api, "/api/alertmanager/alertmanager")

    def dashboards(self) -> dict[str, str]:
        """uid -> folder of every dashboard."""
        found = self._api.get("/api/search", type="dash-db")
        return {dashboard["uid"]: dashboard.get("folderTitle", "") for dashboard in found}

    def panels(self, uid: str) -> list[dict[str, Any]]:
        return self._api.get(f"/api/dashboards/uid/{uid}")["dashboard"]["panels"]

    def run_queries(self, queries: list[dict[str, Any]]) -> dict[str, Any]:
        """refId -> result, for the last 15 minutes. The browser sends the same request for a panel."""
        body = {
            "queries": [{**query, "intervalMs": 15000, "maxDataPoints": 100} for query in queries],
            "from": "now-15m",
            "to": "now",
        }
        return self._api.post("/api/ds/query", body)["results"]
