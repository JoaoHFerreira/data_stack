"""Command line: ``oltp-sim schema apply|drop``, ``seed``, ``simulate``, ``stats``.

Exit codes: 0 ok, 1 runtime failure (database, failed check), 2 invalid usage/config.
Logs go to stderr; with ``--json`` the last line of stdout is one JSON object.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

from oltp_simulator import __version__, checks, schema
from oltp_simulator.config import Config, ConfigError, load_config, parse_mix_override
from oltp_simulator.seed.runner import SeedError, seed
from oltp_simulator.stats import format_table, table_stats
from oltp_simulator.workload.engine import Simulator
from oltp_simulator.workload.scenarios import SCENARIOS

log = logging.getLogger("oltp_simulator")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="oltp-sim", description="OLTP source simulator (PostgreSQL commerce + MySQL operations)"
    )
    p.add_argument("--config", help="YAML config file (default: $OLTP_SIM_CONFIG or built-in defaults)")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--version", action="version", version=f"oltp-sim {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sc = sub.add_parser("schema", help="create or drop the tables of both databases")
    sc_sub = sc.add_subparsers(dest="action", required=True)
    ap = sc_sub.add_parser(
        "apply", help="idempotent: databases, schemas, enums, tables, triggers, publication, grants"
    )
    ap.add_argument("--target", choices=["all", "postgres", "mysql"], default="all")
    ap.add_argument(
        "--no-create-database", action="store_true", help="fail instead of creating missing databases"
    )
    dp = sc_sub.add_parser(
        "drop", help="idempotent: drop every object (or the whole databases with --database)"
    )
    dp.add_argument("--target", choices=["all", "postgres", "mysql"], default="all")
    dp.add_argument("--database", action="store_true", help="drop the databases themselves")

    sd = sub.add_parser("seed", help="load the deterministic history")
    sd.add_argument("--scale", type=float, help="override seed.scale (1 ~ 55k rows, 10 ~ 550k rows)")
    sd.add_argument("--seed", type=int, help="override seed.seed")
    g = sd.add_mutually_exclusive_group()
    g.add_argument("--reset", action="store_true", help="truncate every table first")
    g.add_argument("--if-empty", action="store_true", help="do nothing (exit 0) when data already exists")
    sd.add_argument("--apply-schema", action="store_true", help="run `schema apply` first")
    sd.add_argument("--json", action="store_true", help="print a JSON summary as the last stdout line")

    sm = sub.add_parser("simulate", help="run the OLTP workload")
    sm.add_argument("--rate", type=float, help="target transactions per second (0 = unthrottled)")
    sm.add_argument("--duration", type=float, help="stop after N seconds (0 = until SIGINT/SIGTERM)")
    sm.add_argument("--once", type=int, metavar="N", help="run exactly N ticks and stop")
    sm.add_argument("--seed", type=int, help="override workload.seed")
    sm.add_argument("--mix", help="override weights, e.g. new_order=50,shipment_progress=30")
    sm.add_argument("--stats-interval", type=float, help="seconds between progress lines (0 = off)")
    sm.add_argument("--json", action="store_true", help="print final stats as JSON (last stdout line)")

    st = sub.add_parser("stats", help="row counts and max(updated_at) per table")
    st.add_argument(
        "--check", action="store_true", help="also verify the cross-database invariants (exit 1 if broken)"
    )
    st.add_argument("--json", action="store_true")

    sub.add_parser("scenarios", help="list workload scenarios and default weights")
    return p


def _emit(obj: dict[str, Any]) -> None:
    print(json.dumps(obj, default=str, sort_keys=True), flush=True)


class CommandRunner:
    """Runs one parsed command and returns its exit code."""

    def __init__(self, args: argparse.Namespace, cfg: Config) -> None:
        self.args = args
        self.cfg = cfg

    def run(self) -> int:
        handlers = {
            "scenarios": self.list_scenarios,
            "schema": self.change_schema,
            "seed": self.seed_history,
            "simulate": self.simulate_workload,
            "stats": self.report_stats,
        }
        handler = handlers.get(self.args.command)
        return handler() if handler else 2

    def list_scenarios(self) -> int:
        for name, scenario in SCENARIOS.items():
            print(f"{name:26s} {self.cfg.workload.mix.get(name, 0):6.1f}  {scenario.description}")
        return 0

    def change_schema(self) -> int:
        args = self.args
        if args.action == "apply":
            schema.apply(self.cfg, args.target, create_database=not args.no_create_database)
        else:
            schema.drop(self.cfg, args.target, database=args.database)
        return 0

    def seed_history(self) -> int:
        args = self.args
        cfg = self.cfg
        overrides = _present({"scale": args.scale, "seed": args.seed})
        if overrides:
            cfg = cfg.with_overrides(seed=overrides)
        try:
            result = seed(cfg, reset=args.reset, if_empty=args.if_empty, apply_schema=args.apply_schema)
        except SeedError as exc:
            log.error("%s", exc)  # noqa: TRY400 -- an expected failure: the message is enough, no traceback
            return 1
        if args.json:
            _emit(result.as_dict())
            return 0
        for table, count in result.rows.items():
            print(f"{table:28s} {count:>10,d}")
        return 0

    def simulate_workload(self) -> int:
        args = self.args
        cfg = self.cfg
        overrides: dict[str, Any] = _present(
            {
                "rate": args.rate,
                "duration": args.duration,
                "seed": args.seed,
                "stats_interval": args.stats_interval,
            }
        )
        if args.mix:
            overrides["mix"] = parse_mix_override(args.mix)
        if overrides:
            cfg = cfg.with_overrides(workload=overrides)
        stats = Simulator(cfg, once=args.once, out=sys.stderr).run()
        print(stats.line(), file=sys.stderr)
        if args.json:
            _emit(stats.as_dict())
        else:
            print(json.dumps(stats.as_dict(), indent=2, default=str))
        return 0

    def report_stats(self) -> int:
        tables = table_stats(self.cfg)
        report: dict[str, Any] = {"tables": tables}
        failed = False
        if self.args.check:
            results = checks.run_checks(checks.from_databases(self.cfg))
            report["checks"] = [r.as_dict() for r in results]
            failed = not all(r.ok for r in results)
        if self.args.json:
            _emit(report)
        else:
            print(format_table(tables))
            for check in report.get("checks", []):
                print(_check_line(check))
        return 1 if failed else 0


def _present(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _check_line(check: dict[str, Any]) -> str:
    line = f"check {check['name']:28s} {'OK' if check['ok'] else 'FAIL'} ({check['checked']} checked)"
    if check["ok"]:
        return line
    return line + "".join(f"\n    {problem}" for problem in check["problems"])


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        return CommandRunner(args, load_config(args.config)).run()
    except ConfigError as exc:
        log.error("invalid configuration: %s", exc)  # noqa: TRY400 -- usage error, no traceback
        return 2
    # the CLI is the last line of defence: any failure becomes exit code 1 with a log line
    except Exception as exc:  # noqa: BLE001
        log.error("%s: %s", type(exc).__name__, exc, exc_info=args.log_level == "DEBUG")  # noqa: TRY400
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
