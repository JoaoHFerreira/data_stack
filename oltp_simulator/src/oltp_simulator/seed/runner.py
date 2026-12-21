"""``oltp-sim seed``: load the deterministic history into both databases."""

from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import dataclass, field

from oltp_simulator import schema
from oltp_simulator.config import Config
from oltp_simulator.db import connect_mysql, connect_pg
from oltp_simulator.schema.tables import MYSQL_TABLES, PG_TABLES, table
from oltp_simulator.seed.dataset import DatasetGenerator
from oltp_simulator.seed.loaders import MySqlLoader, PgLoader
from oltp_simulator.seed.plan import SeedPlan
from oltp_simulator.stats import row_counts

log = logging.getLogger(__name__)


class SeedError(RuntimeError):
    pass


@dataclass
class SeedResult:
    skipped: bool
    rows: dict[str, int] = field(default_factory=dict)
    seconds: float = 0.0
    plan: SeedPlan | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "status": "skipped" if self.skipped else "ok",
            "rows": self.rows,
            "total_rows": sum(self.rows.values()),
            "seconds": round(self.seconds, 2),
            "scale": self.plan.scale if self.plan else None,
        }


def truncate_all(cfg: Config) -> None:
    with connect_pg(cfg.postgres) as pg:
        pg.execute(f"TRUNCATE {', '.join(t.name for t in PG_TABLES)} RESTART IDENTITY CASCADE")  # type: ignore[arg-type]
        pg.commit()
    my = connect_mysql(cfg.mysql, autocommit=True)
    try:
        with my.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            for t in reversed(MYSQL_TABLES):
                cur.execute(f"TRUNCATE TABLE `{t.name}`")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
    finally:
        my.close()


def seed(
    cfg: Config,
    *,
    reset: bool = False,
    if_empty: bool = False,
    apply_schema: bool = False,
) -> SeedResult:
    started = time.monotonic()
    if apply_schema:
        schema.apply(cfg)
    existing = row_counts(cfg)
    if any(existing.values()):
        if if_empty:
            log.info("databases already hold data (%d rows); skipping seed", sum(existing.values()))
            return SeedResult(skipped=True, rows=existing, seconds=time.monotonic() - started)
        if not reset:
            raise SeedError(
                f"the databases are not empty ({sum(existing.values())} rows). "
                "Use --reset to truncate them first, or --if-empty to skip."
            )
        log.info("truncating all tables (--reset)")
        truncate_all(cfg)

    gen = DatasetGenerator(cfg.seed)
    log.info(
        "seeding scale=%s seed=%s reference_time=%s plan=%s",
        cfg.seed.scale,
        cfg.seed.seed,
        cfg.seed.reference_time.isoformat(),
        gen.plan,
    )
    counts: Counter[str] = Counter()
    pg = connect_pg(cfg.postgres)
    my = connect_mysql(cfg.mysql, local_infile=cfg.seed.mysql_load_method == "load_data")
    try:
        pg_loader = PgLoader(pg)
        my_loader = MySqlLoader(my, cfg.seed.mysql_load_method)
        for batch in gen.batches():
            if table(batch.table).db == "postgres":
                counts[batch.table] += pg_loader.load(batch.table, batch.rows)
                pg.commit()
            else:
                counts[batch.table] += my_loader.load(batch.table, batch.rows)
                my.commit()
            log.debug("loaded %d rows into %s", len(batch.rows), batch.table)
        pg_loader.reset_sequences([(t.name, t.pk) for t in PG_TABLES])
        pg.commit()
        pg.autocommit = True
        pg.execute("ANALYZE")
        with my.cursor() as cur:
            cur.execute(f"ANALYZE TABLE {', '.join(f'`{t.name}`' for t in MYSQL_TABLES)}")
            cur.fetchall()
    finally:
        pg.close()
        my.close()
    result = SeedResult(skipped=False, rows=dict(counts), seconds=time.monotonic() - started, plan=gen.plan)
    log.info("seed finished: %d rows in %.1fs", sum(counts.values()), result.seconds)
    return result
