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

from oltp_simulator import __version__
from oltp_simulator.config import ConfigError, load_config, parse_mix_override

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
    ap = sc_sub.add_parser("apply", help="idempotent: databases, schemas, enums, tables, triggers, publication, grants")
    ap.add_argument("--target", choices=["all", "postgres", "mysql"], default="all")
    ap.add_argument("--no-create-database", action="store_true", help="fail instead of creating missing databases")
    dp = sc_sub.add_parser("drop", help="idempotent: drop every object (or the whole databases with --database)")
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
    st.add_argument("--check", action="store_true", help="also verify the cross-database invariants (exit 1 if broken)")
    st.add_argument("--json", action="store_true")

    sub.add_parser("scenarios", help="list workload scenarios and default weights")
    return p


def _emit(obj: dict[str, Any]) -> None:
    print(json.dumps(obj, default=str, sort_keys=True), flush=True)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        cfg = load_config(args.config)
        if args.command == "scenarios":
            from oltp_simulator.workload.scenarios import SCENARIOS

            for name, sc in SCENARIOS.items():
                print(f"{name:26s} {cfg.workload.mix.get(name, 0):6.1f}  {sc.description}")
            return 0
        if args.command == "schema":
            from oltp_simulator import schema

            if args.action == "apply":
                schema.apply(cfg, args.target, create_database=not args.no_create_database)
            else:
                schema.drop(cfg, args.target, database=args.database)
            return 0
        if args.command == "seed":
            from oltp_simulator.seed.runner import SeedError, seed

            seed_over = {k: v for k, v in (("scale", args.scale), ("seed", args.seed)) if v is not None}
            if seed_over:
                cfg = cfg.with_overrides(seed=seed_over)
            try:
                result = seed(cfg, reset=args.reset, if_empty=args.if_empty, apply_schema=args.apply_schema)
            except SeedError as exc:
                log.error("%s", exc)
                return 1
            if args.json:
                _emit(result.as_dict())
            else:
                for t, n in result.rows.items():
                    print(f"{t:28s} {n:>10,d}")
            return 0
        if args.command == "simulate":
            from oltp_simulator.workload.engine import Simulator

            over: dict[str, Any] = {}
            for key, val in (
                ("rate", args.rate),
                ("duration", args.duration),
                ("seed", args.seed),
                ("stats_interval", args.stats_interval),
            ):
                if val is not None:
                    over[key] = val
            if args.mix:
                over["mix"] = parse_mix_override(args.mix)
            if over:
                cfg = cfg.with_overrides(workload=over)
            stats = Simulator(cfg, once=args.once, out=sys.stderr).run()
            print(stats.line(), file=sys.stderr)
            if args.json:
                _emit(stats.as_dict())
            else:
                print(json.dumps(stats.as_dict(), indent=2, default=str))
            return 0
        if args.command == "stats":
            from oltp_simulator import checks
            from oltp_simulator.stats import format_table, table_stats

            tables = table_stats(cfg)
            out: dict[str, Any] = {"tables": tables}
            failed = False
            if args.check:
                results = checks.run_checks(checks.from_databases(cfg))
                out["checks"] = [r.as_dict() for r in results]
                failed = not all(r.ok for r in results)
            if args.json:
                _emit(out)
            else:
                print(format_table(tables))
                for r in out.get("checks", []):
                    print(
                        f"check {r['name']:28s} {'OK' if r['ok'] else 'FAIL'} ({r['checked']} checked)"
                        + ("".join(f"\n    {p}" for p in r["problems"]) if not r["ok"] else "")
                    )
            return 1 if failed else 0
    except ConfigError as exc:
        log.error("invalid configuration: %s", exc)
        return 2
    except Exception as exc:
        log.error("%s: %s", type(exc).__name__, exc, exc_info=args.log_level == "DEBUG")
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
