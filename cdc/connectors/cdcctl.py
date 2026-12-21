#!/usr/bin/env python3
"""cdcctl: render Debezium connector configs from templates and manage them through the
Kafka Connect REST API.

Standard library only, so it runs anywhere Python 3.9+ does (a laptop, a CI job, an
Airflow ``bash`` task, a Kubernetes Job).

Instance files (``instances/<domain>/<name>.env``) pick a template and set its
variables::

    TEMPLATE=postgres                 # templates/postgres.json + postgres.defaults.env
    DOMAIN=sales
    SOURCE_NAME=orders_pg
    DB_HOST=orders-db.internal
    ...
    config.heartbeat.action.query=UPDATE public.debezium_heartbeat SET ts = now()

``config.<property>`` lines add or override a connector property verbatim.

Commands (``cdcctl.py <command> --help`` for details)::

    render   INSTANCE...           print the connector JSON ({"name", "config"})
    validate INSTANCE...           ask the plugin to validate the rendered config
    apply    INSTANCE...           create or update (PUT /connectors/<name>/config), idempotent
    list                           connectors with connector/task states
    status   NAME                  full status, including the stack trace of failed tasks
    check    [NAME...]             exit 0 if every connector and task is RUNNING, else 1
    restart  NAME                  restart connector + tasks (--failed-only)
    pause | resume | stop NAME     lifecycle (stop keeps the config, releases the tasks)
    delete   NAME                  remove the connector (prints the slot cleanup for Postgres)
    offsets  NAME                  source offsets (LSN / binlog position) stored by Connect
    reset-offsets NAME             delete stored offsets (connector must be stopped)
    signal-sql INSTANCE --tables   SQL that triggers an incremental snapshot (resnapshot)
    plugins                        installed connector plugins

The Connect URL comes from ``--url`` or ``$CONNECT_URL`` (default http://localhost:8083).
Exit codes: 0 ok, 1 failure (HTTP error, unhealthy connector), 2 usage / invalid instance.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TEMPLATES_DIR = HERE / "templates"
PLACEHOLDER = re.compile(r"\{\{\s*([A-Z][A-Z0-9_]*)\s*\}\}")
CONFIG_PREFIX = "config."
DEFAULT_URL = "http://localhost:8083"
HTTP_NOT_FOUND = 404
QUOTES = "'\""


class UsageError(Exception):
    """Bad arguments or an invalid instance file (exit 2)."""


class ConnectError(Exception):
    """The Connect REST API answered with an error (exit 1)."""


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines. '#' starts a comment line; values may be quoted."""
    values: dict[str, str] = {}
    for number, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise UsageError(f"{path}:{number}: expected KEY=VALUE, got {raw!r}")
        key, value = line.split("=", 1)
        key, value = key.strip(), _unquote(value.strip())
        if not key:
            raise UsageError(f"{path}:{number}: empty key")
        if key in values:
            raise UsageError(f"{path}:{number}: {key} is set twice")
        values[key] = value
    return values


def _unquote(value: str) -> str:
    if len(value) > 1 and value[0] == value[-1] and value[0] in QUOTES:
        return value[1:-1]
    return value


def _resolve(variables: dict[str, str], where: str) -> dict[str, str]:
    """Expand {{NAME}} references between variables (no cycles, no unknown names)."""
    resolved: dict[str, str] = {}

    def expand(name: str, stack: tuple[str, ...]) -> str:
        if name in resolved:
            return resolved[name]
        if name in stack:
            raise UsageError(f"{where}: cyclic reference {' -> '.join(stack + (name,))}")
        if name not in variables:
            raise UsageError(
                f"{where}: unknown variable {{{{{name}}}}} in {stack[-1] if stack else 'template'}"
            )
        value = PLACEHOLDER.sub(lambda m: expand(m.group(1), stack + (name,)), variables[name])
        resolved[name] = value
        return value

    for name in variables:
        expand(name, ())
    return resolved


def render(instance_path: Path, overrides: dict[str, str] | None = None) -> dict[str, Any]:
    """Render an instance file into the connector JSON accepted by the Connect REST API."""
    return InstanceRenderer(Path(instance_path), overrides or {}).render()


class InstanceRenderer:
    def __init__(self, instance_path: Path, overrides: dict[str, str]) -> None:
        self.instance_path = instance_path
        self.instance = parse_env_file(instance_path)
        self.instance.update(overrides)
        self.template_name = self._template_name()
        self.template_path = TEMPLATES_DIR / f"{self.template_name}.json"
        self.defaults_path = TEMPLATES_DIR / f"{self.template_name}.defaults.env"

    def render(self) -> dict[str, Any]:
        if not self.template_path.exists() or not self.defaults_path.exists():
            raise UsageError(
                f"{self.instance_path}: unknown TEMPLATE {self.template_name!r} "
                f"(one of: {', '.join(available_templates())})"
            )
        extra_config = {
            k[len(CONFIG_PREFIX) :]: v for k, v in self.instance.items() if k.startswith(CONFIG_PREFIX)
        }
        resolved = self._resolved_variables()
        text = self.template_path.read_text(encoding="utf-8")
        undefined = sorted(set(PLACEHOLDER.findall(text)) - set(resolved))
        if undefined:
            raise UsageError(
                f"{self.template_path}: placeholder(s) without a default: {', '.join(undefined)}"
            )
        # substitute inside the parsed JSON so values are always valid JSON strings
        document = json.loads(text)
        config = {
            key: PLACEHOLDER.sub(lambda m: resolved[m.group(1)], value)
            for key, value in document["config"].items()
        }
        for key, value in extra_config.items():
            config[key] = PLACEHOLDER.sub(lambda m: resolved.get(m.group(1), m.group(0)), value)
        name = PLACEHOLDER.sub(lambda m: resolved[m.group(1)], document["name"])
        return {"name": name, "config": config, "_variables": resolved, "_template": self.template_name}

    def _template_name(self) -> str:
        template_name = self.instance.pop("TEMPLATE", None)
        if not template_name:
            raise UsageError(
                f"{self.instance_path}: TEMPLATE is required (one of: {', '.join(available_templates())})"
            )
        return template_name

    def _resolved_variables(self) -> dict[str, str]:
        defaults = parse_env_file(self.defaults_path)
        variables = {k: v for k, v in self.instance.items() if not k.startswith(CONFIG_PREFIX)}
        unknown = sorted(set(variables) - set(defaults))
        if unknown:
            raise UsageError(
                f"{self.instance_path}: unknown variable(s) {', '.join(unknown)} for template "
                f"{self.template_name!r}; use config.<property>=... to set a connector property directly"
            )
        merged = {**defaults, **variables}
        missing = sorted(k for k, v in merged.items() if v == "")
        if missing:
            raise UsageError(f"{self.instance_path}: required variable(s) not set: {', '.join(missing)}")
        return _resolve(merged, str(self.instance_path))


def available_templates() -> list[str]:
    return sorted(p.stem for p in TEMPLATES_DIR.glob("*.json"))


def public(document: dict[str, Any]) -> dict[str, Any]:
    """The connector JSON without cdcctl's private keys."""
    return {"name": document["name"], "config": document["config"]}


class Connect:
    def __init__(self, url: str, timeout: float = 30.0):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def request(self, method: str, path: str, body: Any = None, ok_missing: bool = False) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if ok_missing and exc.code == HTTP_NOT_FOUND:
                return None
            raise ConnectError(f"{method} {path}: HTTP {exc.code}: {_error_detail(exc)}") from None
        except urllib.error.URLError as exc:
            raise ConnectError(f"{method} {self.url}{path}: {exc.reason}") from None
        return json.loads(raw) if raw else None

    def status(self, name: str) -> dict[str, Any] | None:
        return self.request("GET", f"/connectors/{_url_quote(name)}/status", ok_missing=True)

    def names(self) -> list[str]:
        return sorted(self.request("GET", "/connectors"))


def _error_detail(exc: urllib.error.HTTPError) -> str:
    detail = exc.read().decode(errors="replace")
    try:
        return json.loads(detail).get("message", detail)
    except ValueError:
        return detail


def _url_quote(name: str) -> str:
    return urllib.parse.quote(name, safe="")


def unhealthy(status: dict[str, Any] | None) -> list[str]:
    """Problems in a connector status (empty list = healthy)."""
    if status is None:
        return ["not found"]
    problems = []
    if status["connector"]["state"] != "RUNNING":
        problems.append(f"connector {status['connector']['state']}")
    tasks = status.get("tasks") or []
    if not tasks:
        problems.append("no tasks")
    problems.extend(_task_problem(task) for task in tasks if task["state"] != "RUNNING")
    return problems


def _task_problem(task: dict[str, Any]) -> str:
    trace = (task.get("trace") or "").strip().splitlines()
    return f"task {task['id']} {task['state']}" + (f": {trace[0]}" if trace else "")


def cmd_render(args: argparse.Namespace) -> int:
    docs = [public(render(path, _overrides(args))) for path in args.instances]
    print(json.dumps(docs[0] if len(docs) == 1 else docs, indent=2))
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    connect = Connect(args.url)
    failures = 0
    for path in args.instances:
        doc = render(path, _overrides(args))
        plugin = doc["config"]["connector.class"].rsplit(".", 1)[-1]
        result = connect.request("PUT", f"/connector-plugins/{plugin}/config/validate", doc["config"])
        errors = [
            f"{item['value']['name']}: {'; '.join(item['value']['errors'])}"
            for item in result.get("configs", [])
            if item["value"].get("errors")
        ]
        if errors:
            failures += 1
            print(f"{doc['name']}: INVALID", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
        else:
            print(f"{doc['name']}: valid")
    return 1 if failures else 0


def cmd_apply(args: argparse.Namespace) -> int:
    connect = Connect(args.url)
    for path in args.instances:
        doc = render(path, _overrides(args))
        name = doc["name"]
        if args.dry_run:
            print(json.dumps(public(doc), indent=2))
            continue
        existed = connect.status(name) is not None
        connect.request("PUT", f"/connectors/{_url_quote(name)}/config", doc["config"])
        print(f"{name}: {'updated' if existed else 'created'}")
        if args.wait and not _wait_until_running(connect, name, args.wait):
            return 1
    return 0


def _wait_until_running(connect: Connect, name: str, seconds: int) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        problems = unhealthy(connect.status(name))
        if not problems:
            print(f"{name}: RUNNING")
            return True
        if time.monotonic() > deadline:
            print(f"{name}: not running after {seconds}s: {'; '.join(problems)}", file=sys.stderr)
            return False
        time.sleep(1)


def cmd_list(args: argparse.Namespace) -> int:
    connect = Connect(args.url)
    expanded = connect.request("GET", "/connectors?expand=status") or {}
    if args.json:
        print(json.dumps(expanded, indent=2))
        return 0
    for name in sorted(expanded):
        status = expanded[name]["status"]
        tasks = ",".join(f"{t['id']}:{t['state']}" for t in status.get("tasks", [])) or "-"
        print(f"{name}\t{status['connector']['state']}\ttasks={tasks}\t{status.get('type', '')}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    status = Connect(args.url).status(args.name)
    if status is None:
        print(f"{args.name}: not found", file=sys.stderr)
        return 1
    print(json.dumps(status, indent=2))
    return 0 if not unhealthy(status) else 1


def cmd_check(args: argparse.Namespace) -> int:
    connect = Connect(args.url)
    names = args.names or connect.names()
    if not names:
        print("no connectors", file=sys.stderr)
        return 1
    bad = 0
    for name in names:
        problems = unhealthy(connect.status(name))
        if problems and args.restart_failed and problems != ["not found"]:
            connect.request(
                "POST", f"/connectors/{_url_quote(name)}/restart?includeTasks=true&onlyFailed=true"
            )
            print(f"{name}: restarted failed instances ({'; '.join(problems)})", file=sys.stderr)
        if problems:
            bad += 1
            print(f"{name}: UNHEALTHY: {'; '.join(problems)}")
        else:
            print(f"{name}: RUNNING")
    return 1 if bad else 0


def cmd_restart(args: argparse.Namespace) -> int:
    query = "includeTasks=true" + ("&onlyFailed=true" if args.failed_only else "")
    Connect(args.url).request("POST", f"/connectors/{_url_quote(args.name)}/restart?{query}")
    print(f"{args.name}: restart requested")
    return 0


def _lifecycle(verb: str):
    def run(args: argparse.Namespace) -> int:
        Connect(args.url).request("PUT", f"/connectors/{_url_quote(args.name)}/{verb}")
        print(f"{args.name}: {verb} requested")
        return 0

    return run


def cmd_delete(args: argparse.Namespace) -> int:
    connect = Connect(args.url)
    config = connect.request("GET", f"/connectors/{_url_quote(args.name)}/config", ok_missing=True)
    if config is None:
        print(f"{args.name}: not found")
        return 0
    connect.request("DELETE", f"/connectors/{_url_quote(args.name)}")
    print(f"{args.name}: deleted")
    if config.get("connector.class", "").endswith("PostgresConnector"):
        slot = config.get("slot.name", "debezium")
        publication = config.get("publication.name", "dbz_publication")
        print(
            "\nThe replication slot is NOT dropped with the connector and keeps WAL on the server\n"
            "until it is. If the connector is gone for good, run on the database:\n"
            f"  SELECT pg_drop_replication_slot('{slot}');\n"
            f"  DROP PUBLICATION IF EXISTS {publication};",
            file=sys.stderr,
        )
    return 0


def cmd_offsets(args: argparse.Namespace) -> int:
    print(
        json.dumps(Connect(args.url).request("GET", f"/connectors/{_url_quote(args.name)}/offsets"), indent=2)
    )
    return 0


def cmd_reset_offsets(args: argparse.Namespace) -> int:
    connect = Connect(args.url)
    status = connect.status(args.name)
    if status is None:
        print(f"{args.name}: not found", file=sys.stderr)
        return 1
    if status["connector"]["state"] != "STOPPED":
        print(
            f"{args.name}: is {status['connector']['state']}; run 'cdcctl stop {args.name}' first",
            file=sys.stderr,
        )
        return 1
    connect.request("DELETE", f"/connectors/{_url_quote(args.name)}/offsets")
    print(f"{args.name}: offsets deleted; 'cdcctl resume {args.name}' starts over according to snapshot.mode")
    return 0


def cmd_signal_sql(args: argparse.Namespace) -> int:
    doc = render(args.instance, _overrides(args))
    collection = doc["config"].get("signal.data.collection")
    if not collection:
        raise UsageError("the connector has no signal.data.collection")
    tables = [t.strip() for t in args.tables.split(",") if t.strip()]
    if not tables:
        raise UsageError("--tables needs at least one table")
    payload = {"data-collections": tables, "type": args.type.upper()}
    if args.condition:
        payload["additional-conditions"] = [{"data-collection": t, "filter": args.condition} for t in tables]
    signal_id = args.id or f"resnapshot-{int(time.time())}"
    data = json.dumps(payload).replace("'", "''")
    print(f"INSERT INTO {collection} (id, type, data) VALUES ('{signal_id}', 'execute-snapshot', '{data}');")
    return 0


def cmd_plugins(args: argparse.Namespace) -> int:
    for plugin in Connect(args.url).request("GET", "/connector-plugins"):
        print(f"{plugin['class']}\t{plugin.get('version', '')}\t{plugin.get('type', '')}")
    return 0


def _overrides(args: argparse.Namespace) -> dict[str, str]:
    overrides = {}
    for item in getattr(args, "set", None) or []:
        if "=" not in item:
            raise UsageError(f"--set expects KEY=VALUE, got {item!r}")
        key, value = item.split("=", 1)
        overrides[key.strip()] = value
    return overrides


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cdcctl", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--url", default=os.environ.get("CONNECT_URL", DEFAULT_URL), help="Kafka Connect REST URL"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    _add_instance_commands(sub)
    _add_connector_commands(sub)
    return parser


def _with_instances(p: argparse.ArgumentParser) -> None:
    p.add_argument("instances", nargs="+", type=Path, help="instance .env file(s)")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="override a variable (repeatable)")


def _add_instance_commands(sub: Any) -> None:
    p = sub.add_parser("render", help="print the rendered connector JSON")
    _with_instances(p)
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("validate", help="validate rendered configs with the connector plugin")
    _with_instances(p)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("apply", help="create or update connectors (idempotent)")
    _with_instances(p)
    p.add_argument("--dry-run", action="store_true", help="print what would be sent")
    p.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="wait until RUNNING")
    p.set_defaults(func=cmd_apply)


def _add_connector_commands(sub: Any) -> None:

    p = sub.add_parser("list", help="connectors and their states")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("status", help="status of one connector")
    p.add_argument("name")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("check", help="exit 1 unless every connector and task is RUNNING")
    p.add_argument("names", nargs="*")
    p.add_argument("--restart-failed", action="store_true", help="restart FAILED connectors/tasks")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("restart", help="restart a connector and its tasks")
    p.add_argument("name")
    p.add_argument("--failed-only", action="store_true")
    p.set_defaults(func=cmd_restart)

    for verb in ("pause", "resume", "stop"):
        p = sub.add_parser(verb, help=f"{verb} a connector")
        p.add_argument("name")
        p.set_defaults(func=_lifecycle(verb))

    p = sub.add_parser("delete", help="delete a connector")
    p.add_argument("name")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("offsets", help="show stored source offsets")
    p.add_argument("name")
    p.set_defaults(func=cmd_offsets)

    p = sub.add_parser("reset-offsets", help="delete stored source offsets of a STOPPED connector")
    p.add_argument("name")
    p.set_defaults(func=cmd_reset_offsets)

    p = sub.add_parser("signal-sql", help="print the SQL that triggers an incremental snapshot")
    p.add_argument("instance", type=Path)
    p.add_argument("--tables", required=True, help="comma-separated data collections, e.g. public.orders")
    p.add_argument("--type", default="incremental", choices=["incremental", "blocking"])
    p.add_argument("--condition", help="optional SQL filter, e.g. \"updated_at > '2025-01-01'\"")
    p.add_argument("--id", help="signal id (default resnapshot-<epoch>)")
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p.set_defaults(func=cmd_signal_sql)

    p = sub.add_parser("plugins", help="installed connector plugins")
    p.set_defaults(func=cmd_plugins)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except UsageError as exc:
        print(f"cdcctl: {exc}", file=sys.stderr)
        return 2
    except (ConnectError, OSError) as exc:
        print(f"cdcctl: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
