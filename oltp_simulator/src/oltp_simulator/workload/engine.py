"""``oltp-sim simulate``: the long-running workload loop.

* Picks a scenario per tick from the configured mix (seeded, so the sequence of
  picks is reproducible); a scenario that does not apply (``Skip``) lets the
  engine pick again, up to 3 times per tick.
* Rate limiting: ticks are scheduled every ``1/rate`` seconds; when the database
  is slower than the target the loop runs flat out but never bursts to catch up.
* Pools are refreshed every ``pool_refresh_every`` ticks (count-based => deterministic).
* SIGINT/SIGTERM finish the current transaction, print the final stats, exit 0.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, TextIO

import psycopg
import pymysql

from oltp_simulator.config import Config
from oltp_simulator.rng import Rand, cumulative
from oltp_simulator.workload.context import Context, OpKey, Skip
from oltp_simulator.workload.scenarios import SCENARIOS

log = logging.getLogger(__name__)
MYSQL_CONNECTION_CODES = {2003, 2006, 2013, 2014, 2055, 4031}


def is_connection_error(exc: BaseException) -> bool:
    """Lost/refused connections (reconnect) vs. statement errors (just roll back)."""
    if isinstance(exc, psycopg.OperationalError):
        return exc.sqlstate is None or exc.sqlstate.startswith("08") or exc.sqlstate.startswith("57P")
    if isinstance(exc, pymysql.err.InterfaceError):
        return True
    if isinstance(exc, pymysql.err.OperationalError):
        return bool(exc.args) and exc.args[0] in MYSQL_CONNECTION_CODES
    return False


class WorkloadAborted(RuntimeError):
    pass


class RateLimiter:
    """Fixed-interval scheduler without catch-up bursts. ``rate <= 0`` = unthrottled."""

    def __init__(self, rate: float, clock: Any = time.monotonic) -> None:
        self.interval = 1.0 / rate if rate > 0 else 0.0
        self.clock = clock
        self.next_at = clock()

    def delay(self) -> float:
        """Seconds to wait before the next tick (and books that tick)."""
        if self.interval == 0:
            return 0.0
        now = self.clock()
        wait = max(0.0, self.next_at - now)
        self.next_at = max(self.next_at, now) + self.interval
        return wait


class MixPicker:
    def __init__(self, mix: dict[str, float], seed: int) -> None:
        self.names = [n for n, w in mix.items() if w > 0]
        self.cum = cumulative([mix[n] for n in self.names])
        self.rng = Rand(seed, "workload-mix")

    def pick(self) -> str:
        return self.rng.pick_cum(self.names, self.cum)


@dataclass
class WorkloadStats:
    target_rate: float
    started: float = field(default_factory=time.monotonic)
    ticks: int = 0
    committed: int = 0
    skipped: int = 0
    errors: int = 0
    scenarios: dict[str, Counter[str]] = field(default_factory=dict)
    ops: Counter[OpKey] = field(default_factory=Counter)
    latencies: list[float] = field(default_factory=list)
    stopped_by: str = "completed"

    def scenario(self, name: str) -> Counter[str]:
        return self.scenarios.setdefault(name, Counter())

    @property
    def elapsed(self) -> float:
        return max(time.monotonic() - self.started, 1e-9)

    def totals(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {"postgres": Counter(), "mysql": Counter()}  # type: ignore[dict-item]
        for (db, _, op), n in self.ops.items():
            out[db][op] += n
        return {db: dict(c) for db, c in out.items()}

    def as_dict(self) -> dict[str, Any]:
        lat = sorted(self.latencies)

        def pct(p: float) -> float:
            return round(lat[min(len(lat) - 1, int(p * len(lat)))] * 1000, 2) if lat else 0.0

        ops: dict[str, dict[str, dict[str, int]]] = {}
        for (db, table, op), n in sorted(self.ops.items()):
            ops.setdefault(db, {}).setdefault(table, {})[op] = n
        return {
            "status": "ok",
            "stopped_by": self.stopped_by,
            "elapsed_s": round(self.elapsed, 2),
            "target_rate": self.target_rate,
            "ticks": self.ticks,
            "committed": self.committed,
            "skipped": self.skipped,
            "errors": self.errors,
            "tx_per_s": round(self.committed / self.elapsed, 2),
            "scenarios": {k: dict(v) for k, v in sorted(self.scenarios.items())},
            "operations": ops,
            "totals": self.totals(),
            "latency_ms": {"p50": pct(0.5), "p95": pct(0.95), "max": pct(1.0)},
        }

    def line(self) -> str:
        t = self.totals()
        pg, my = t["postgres"], t["mysql"]
        return (
            f"[{self.elapsed:7.1f}s] committed={self.committed} ({self.committed / self.elapsed:.1f}/s) "
            f"skipped={self.skipped} errors={self.errors} | postgres i/u/d={pg.get('insert', 0)}/"
            f"{pg.get('update', 0)}/{pg.get('delete', 0)} mysql i/u/d={my.get('insert', 0)}/"
            f"{my.get('update', 0)}/{my.get('delete', 0)}"
        )


class Simulator:
    def __init__(self, cfg: Config, *, once: int | None = None, out: TextIO | None = None) -> None:
        self.cfg = cfg
        self.w = cfg.workload
        self.once = once
        self.out = out
        self.stop = threading.Event()

    def request_stop(self, *_: Any) -> None:
        log.info("stop requested; finishing the current transaction")
        self.stop.set()

    def run(self) -> WorkloadStats:
        w = self.w
        stats = WorkloadStats(target_rate=w.rate)
        picker = MixPicker(w.mix, w.seed)
        limiter = RateLimiter(w.rate)
        previous = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, self.request_stop)
        ctx = Context(self.cfg, w.seed)
        try:
            ctx.refresh()
            deadline = time.monotonic() + w.duration if w.duration > 0 else None
            next_report = time.monotonic() + w.stats_interval if w.stats_interval > 0 else None
            consecutive = 0
            while not self.stop.is_set():
                if self.once is not None and stats.ticks >= self.once:
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    stats.stopped_by = "duration"
                    break
                wait = limiter.delay()
                if wait and self.stop.wait(wait):
                    break
                stats.ticks += 1
                if stats.ticks % w.pool_refresh_every == 0:
                    ctx.refresh()
                ok = self._tick(ctx, picker, stats)
                consecutive = 0 if ok else consecutive + 1
                if consecutive >= w.max_consecutive_errors:
                    raise WorkloadAborted(f"{consecutive} consecutive failed transactions; giving up")
                if next_report is not None and time.monotonic() >= next_report:
                    self._print(stats.line())
                    next_report += w.stats_interval
            if self.stop.is_set():
                stats.stopped_by = "signal"
        finally:
            ctx.close()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        return stats

    def _tick(self, ctx: Context, picker: MixPicker, stats: WorkloadStats) -> bool:
        """One tick = at most one committed transaction. Returns False on error."""
        for _ in range(3):
            name = picker.pick()
            sc = stats.scenario(name)
            sc["picked"] += 1
            t0 = time.monotonic()
            try:
                SCENARIOS[name].fn(ctx)
                ops = ctx.commit()
            except Skip:
                ctx.rollback()
                sc["skipped"] += 1
                stats.skipped += 1
                continue
            except Exception as exc:
                ctx.rollback()
                sc["errors"] += 1
                stats.errors += 1
                if is_connection_error(exc):
                    log.warning("%s failed (connection lost): %s; reconnecting", name, exc)
                    try:
                        ctx.reconnect()
                    except Exception as exc2:
                        log.warning("reconnect failed: %s", exc2)
                        time.sleep(1)
                else:
                    log.warning("%s failed: %s: %s", name, type(exc).__name__, exc)
                return False
            stats.latencies.append(time.monotonic() - t0)
            if len(stats.latencies) > 100_000:
                stats.latencies = stats.latencies[-50_000:]
            sc["ok"] += 1
            stats.committed += 1
            stats.ops.update(ops)
            return True
        return True

    def _print(self, text: str) -> None:
        if self.out is not None:
            print(text, file=self.out, flush=True)
        else:
            log.info(text)
