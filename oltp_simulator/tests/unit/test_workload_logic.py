"""Workload logic that needs no database: rate limiter, mix picking, pools, stats."""

from __future__ import annotations

from collections import Counter

import pytest

from oltp_simulator.config import DEFAULT_MIX
from oltp_simulator.rng import Rand
from oltp_simulator.workload.context import POOL_QUERIES, Pool, SkipScenarioError
from oltp_simulator.workload.engine import MixPicker, RateLimiter, WorkloadStats
from oltp_simulator.workload.scenarios import SCENARIOS


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_rate_limiter_spaces_ticks() -> None:
    clock = FakeClock()
    rl = RateLimiter(10, clock)
    waits = []
    for _ in range(5):
        w = rl.delay()
        waits.append(round(w, 6))
        clock.t += w  # the caller sleeps
    assert waits == [0.0, 0.1, 0.1, 0.1, 0.1]


def test_rate_limiter_does_not_burst_after_a_stall() -> None:
    clock = FakeClock()
    rl = RateLimiter(10, clock)
    rl.delay()
    clock.t += 5.0  # a 5 s stall (slow database)
    assert rl.delay() == 0.0
    assert rl.delay() == pytest.approx(0.1)  # back to the normal spacing, no catch-up burst


def test_unthrottled() -> None:
    assert RateLimiter(0).delay() == 0.0


def test_ticks_per_second_over_a_simulated_minute() -> None:
    clock = FakeClock()
    rl = RateLimiter(25, clock)
    ticks = 0
    start = clock.t
    while clock.t - start < 60:
        clock.t += rl.delay() + 0.001  # each transaction takes 1 ms
        ticks += 1
    assert 25 * 60 * 0.98 <= ticks <= 25 * 60 * 1.02


def test_mix_picker_follows_weights() -> None:
    picker = MixPicker(DEFAULT_MIX, seed=7)
    n = 50_000
    counts = Counter(picker.pick() for _ in range(n))
    total = sum(DEFAULT_MIX.values())
    for name, w in DEFAULT_MIX.items():
        expected = n * w / total
        assert abs(counts[name] - expected) < 5 * expected**0.5 + 5, name


def test_mix_picker_is_deterministic_and_skips_zero_weights() -> None:
    a = [MixPicker({"new_order": 1, "price_change": 0}, 3).pick() for _ in range(5)]
    assert set(a) == {"new_order"}
    p1, p2 = MixPicker(DEFAULT_MIX, 9), MixPicker(DEFAULT_MIX, 9)
    assert [p1.pick() for _ in range(100)] == [p2.pick() for _ in range(100)]


def test_pool_take_add_discard() -> None:
    pool = Pool("p")
    pool.replace([1, 2, 3])
    pool.add(3)
    pool.add(4)
    pool.discard(2)
    rng = Rand(1, "pool")
    taken = sorted(pool.take(rng) for _ in range(3))
    assert taken == [1, 3, 4]
    with pytest.raises(SkipScenarioError):
        pool.take(rng)


def test_every_scenario_is_registered_and_documented() -> None:
    assert set(SCENARIOS) == set(DEFAULT_MIX)
    assert all(s.description for s in SCENARIOS.values())


def test_pool_queries_are_ordered() -> None:
    assert all("ORDER BY" in sql and "LIMIT %s" in sql for _, sql in POOL_QUERIES.values())


def test_stats_report() -> None:
    s = WorkloadStats(target_rate=5)
    s.committed = 10
    s.ops.update(
        {
            ("postgres", "sales.orders", "insert"): 3,
            ("mysql", "shipments", "update"): 2,
            ("postgres", "crm.customers", "delete"): 1,
        }
    )
    s.latencies = [0.01, 0.02, 0.03]
    d = s.as_dict()
    assert d["totals"] == {"postgres": {"insert": 3, "delete": 1}, "mysql": {"update": 2}}
    assert d["operations"]["postgres"]["sales.orders"] == {"insert": 3}
    assert d["latency_ms"]["max"] == 30.0
    assert "mysql i/u/d=0/2/0" in s.line()
