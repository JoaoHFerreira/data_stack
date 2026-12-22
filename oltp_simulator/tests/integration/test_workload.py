from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from oltp_simulator import checks
from oltp_simulator.config import Config
from oltp_simulator.db import connect_mysql
from oltp_simulator.stats import fingerprints
from oltp_simulator.workload.engine import Simulator

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def test_workload_produces_inserts_updates_deletes_in_both_databases(
    db_factory: Callable[..., Config],
) -> None:
    cfg = db_factory()
    stats = Simulator(cfg, once=1500).run().as_dict()
    assert stats["errors"] == 0
    assert stats["committed"] >= 1400
    for db in ("postgres", "mysql"):
        for op in ("insert", "update", "delete"):
            assert stats["totals"][db].get(op, 0) > 0, (db, op)
    ops = stats["operations"]
    for table in ("sales.orders", "sales.order_items", "sales.payments"):
        assert ops["postgres"][table]["insert"] > 0
    assert ops["postgres"]["sales.order_items"].get("delete", 0) > 0
    assert ops["postgres"]["crm.customers"].get("delete", 0) > 0
    for table in ("shipments", "shipment_events", "stock_movements", "inventory"):
        assert sum(ops["mysql"][table].values()) > 0
    # invariants still hold after the workload
    results = checks.run_checks(checks.from_databases(cfg))
    assert [r.name for r in results if not r.ok] == [], [r.problems[:3] for r in results if not r.ok]


def test_mix_is_respected(db_factory: Callable[..., Config]) -> None:
    mix = {"new_order": 6, "payment_progress": 3, "price_change": 1}
    cfg = db_factory(mix=mix)
    stats = Simulator(cfg, once=1000).run().as_dict()
    picked = {k: v.get("picked", 0) for k, v in stats["scenarios"].items()}
    assert set(picked) <= set(mix)
    total = sum(picked.values())
    for name, w in mix.items():
        assert abs(picked[name] / total - w / 10) < 0.05, (name, picked)


def test_workload_is_deterministic(db_factory: Callable[..., Config]) -> None:
    a, b = db_factory(), db_factory()
    sa, sb = Simulator(a, once=400).run().as_dict(), Simulator(b, once=400).run().as_dict()
    assert sa["scenarios"] == sb["scenarios"] and sa["operations"] == sb["operations"]
    assert fingerprints(a, exclude_time_columns=True) == fingerprints(b, exclude_time_columns=True)


def test_a_repeated_shipment_event_differs_only_in_its_id(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory(mix={"shipment_progress": 1})
    cfg = replace(cfg, seed=replace(cfg.seed, messiness=0.5))  # many webhook retries
    with connect_mysql(cfg.mysql, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT max(event_id) FROM shipment_events")
        (last_seeded,) = cur.fetchone()
        Simulator(cfg, once=300).run()
        cur.execute(
            "SELECT count(*), sum(retry.event_time = event.event_time) "
            "FROM shipment_events event JOIN shipment_events retry "
            "ON retry.event_id = event.event_id + 1 AND retry.shipment_id = event.shipment_id "
            "AND retry.event_type = event.event_type AND retry.location = event.location "
            "AND retry.description = event.description "
            "AND retry.carrier_payload <=> event.carrier_payload "
            "WHERE event.event_id > %s",
            (last_seeded,),
        )
        retries, with_the_same_time = cur.fetchone()
    assert retries > 0 and with_the_same_time == retries


def test_rate_limit_is_roughly_respected(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory(rate=20, duration=4)
    t0 = time.monotonic()
    stats = Simulator(cfg).run().as_dict()
    elapsed = time.monotonic() - t0
    assert stats["stopped_by"] == "duration" and 3.5 < elapsed < 6
    assert 15 <= stats["ticks"] / 4 <= 22


def test_cli_graceful_shutdown_on_sigterm(db_factory: Callable[..., Config]) -> None:
    cfg = db_factory()
    env = dict(
        os.environ,
        OLTP_PG_HOST=cfg.postgres.host,
        OLTP_PG_PORT=str(cfg.postgres.port),
        OLTP_PG_USER=cfg.postgres.user,
        OLTP_PG_DATABASE=cfg.postgres.database,
        OLTP_PG_PASSWORD=os.environ["OLTP_IT_PG_PASSWORD"],
        OLTP_MYSQL_HOST=cfg.mysql.host,
        OLTP_MYSQL_PORT=str(cfg.mysql.port),
        OLTP_MYSQL_USER=cfg.mysql.user,
        OLTP_MYSQL_DATABASE=cfg.mysql.database,
        OLTP_MYSQL_PASSWORD=os.environ["OLTP_IT_MYSQL_PASSWORD"],
    )
    env.pop("OLTP_SIM_CONFIG", None)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "oltp_simulator",
            "simulate",
            "--rate",
            "30",
            "--json",
            "--stats-interval",
            "1",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=ROOT,
    )
    time.sleep(3)
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    final = json.loads(out.strip().splitlines()[-1])
    assert final["stopped_by"] == "signal" and final["committed"] > 20
    assert "committed=" in err
    stats = subprocess.run(
        [sys.executable, "-m", "oltp_simulator", "stats", "--check", "--json"],
        env=env,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
        check=False,
    )
    assert stats.returncode == 0, stats.stdout + stats.stderr
    checks = json.loads(stats.stdout.splitlines()[-1])["checks"]
    assert all(c["ok"] for c in checks)
