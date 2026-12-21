"""``oltp-sim simulate``: the long-running workload loop.

* Picks a scenario per tick from the configured mix (seeded, so the sequence of
  picks is reproducible); a scenario that does not apply (``SkipScenarioError``) lets the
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
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TextIO

import psycopg
import pymysql

from oltp_simulator.config import Config
from oltp_simulator.rng import Rand, cumulative
from oltp_simulator.workload.context import Context, OpKey, SkipScenarioError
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


class WorkloadAbortedError(RuntimeError):
    pass


SCENARIO_PICKS_PER_TICK = 3
MAX_KEPT_LATENCIES = 100_000
KEPT_LATENCIES_AFTER_TRIM = 50_000


class ProgressReporter:
    def __init__(self, interval: float, emit: Callable[[str], None]) -> None:
        self._interval = interval
        self._emit = emit
        self._next = time.monotonic() + interval if interval > 0 else None

    def report_if_due(self, stats: WorkloadStats) -> None:
        if self._next is None or time.monotonic() < self._next:
            return
        self._emit(stats.line())
        self._next += self._interval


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

    def record_commit(self, name: str, latency: float, ops: Counter[OpKey]) -> None:
        self.latencies.append(latency)
        if len(self.latencies) > MAX_KEPT_LATENCIES:
            self.latencies = self.latencies[-KEPT_LATENCIES_AFTER_TRIM:]
        self.scenario(name)["ok"] += 1
        self.committed += 1
        self.ops.update(ops)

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
        stats = WorkloadStats(target_rate=self.w.rate)
        previous = self._install_signal_handlers()
        ctx = Context(self.cfg, self.w.seed)
        try:
            ctx.refresh()
            self._loop(ctx, stats)
            if self.stop.is_set():
                stats.stopped_by = "signal"
        finally:
            ctx.close()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        return stats

    def _install_signal_handlers(self) -> dict[int, Any]:
        if threading.current_thread() is not threading.main_thread():
            return {}
        return {sig: signal.signal(sig, self.request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}

    def _loop(self, ctx: Context, stats: WorkloadStats) -> None:
        w = self.w
        picker = MixPicker(w.mix, w.seed)
        limiter = RateLimiter(w.rate)
        deadline = time.monotonic() + w.duration if w.duration > 0 else None
        reporter = ProgressReporter(w.stats_interval, self._print)
        consecutive_failures = 0
        while not self.stop.is_set() and not self._reached_limit(stats, deadline):
            wait = limiter.delay()
            if wait and self.stop.wait(wait):
                return
            stats.ticks += 1
            if stats.ticks % w.pool_refresh_every == 0:
                ctx.refresh()
            committed = self._tick(ctx, picker, stats)
            consecutive_failures = 0 if committed else consecutive_failures + 1
            if consecutive_failures >= w.max_consecutive_errors:
                raise WorkloadAbortedError(
                    f"{consecutive_failures} consecutive failed transactions; giving up"
                )
            reporter.report_if_due(stats)

    def _reached_limit(self, stats: WorkloadStats, deadline: float | None) -> bool:
        if self.once is not None and stats.ticks >= self.once:
            return True
        if deadline is not None and time.monotonic() >= deadline:
            stats.stopped_by = "duration"
            return True
        return False

    def _tick(self, ctx: Context, picker: MixPicker, stats: WorkloadStats) -> bool:
        """One tick = at most one committed transaction. Returns False on error."""
        for _ in range(SCENARIO_PICKS_PER_TICK):
            name = picker.pick()
            counters = stats.scenario(name)
            counters["picked"] += 1
            started = time.monotonic()
            try:
                SCENARIOS[name].fn(ctx)
                ops = ctx.commit()
            except SkipScenarioError:
                ctx.rollback()
                counters["skipped"] += 1
                stats.skipped += 1
                continue
            # any scenario failure is counted and survived; max_consecutive_errors bounds the damage
            except Exception as exc:  # noqa: BLE001
                self._record_failure(ctx, name, exc, stats)
                return False
            stats.record_commit(name, time.monotonic() - started, ops)
            return True
        return True

    @staticmethod
    def _record_failure(ctx: Context, name: str, exc: Exception, stats: WorkloadStats) -> None:
        ctx.rollback()
        stats.scenario(name)["errors"] += 1
        stats.errors += 1
        if not is_connection_error(exc):
            log.warning("%s failed: %s: %s", name, type(exc).__name__, exc)
            return
        log.warning("%s failed (connection lost): %s; reconnecting", name, exc)
        try:
            ctx.reconnect()
        except Exception as reconnect_error:  # noqa: BLE001 -- keep running; the next tick retries
            log.warning("reconnect failed: %s", reconnect_error)
            time.sleep(1)

    def _print(self, text: str) -> None:
        if self.out is not None:
            print(text, file=self.out, flush=True)
        else:
            log.info(text)
