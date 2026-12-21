"""Deterministic randomness.

Every generator gets its own ``random.Random`` (and, when it needs names or
addresses, its own seeded ``Faker``) derived from the global seed plus a stable
label. Labels are hashed with BLAKE2 -- never with ``hash()``, which is salted per
process -- so the same seed produces the same data on every machine and run.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from bisect import bisect_right
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TypeVar

from faker import Faker

T = TypeVar("T")

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CENT = Decimal("0.01")


def derive_seed(seed: int, *labels: object) -> int:
    """Stable 64-bit seed for (seed, labels...)."""
    text = ":".join([str(seed), *map(str, labels)])
    return int.from_bytes(hashlib.blake2b(text.encode(), digest_size=8).digest(), "big")


class Rand(random.Random):
    """``random.Random`` with a few domain helpers. Always seeded explicitly."""

    def __init__(self, seed: int, *labels: object) -> None:
        super().__init__(derive_seed(seed, *labels))

    def chance(self, p: float) -> bool:
        return self.random() < p

    def sometimes(self, p: float, make: Callable[[], T]) -> T | None:
        """``make()`` with probability ``p``, else None; the draw happens before ``make``."""
        return make() if self.chance(p) else None

    def pick(self, items: Sequence[T], weights: Sequence[float] | None = None) -> T:
        if weights is None:
            return items[self.randrange(len(items))]
        return self.choices(items, weights=weights, k=1)[0]

    def pick_cum(self, items: Sequence[T], cum_weights: Sequence[float]) -> T:
        """Weighted pick with pre-computed cumulative weights (O(log n))."""
        x = self.random() * cum_weights[-1]
        return items[bisect_right(cum_weights, x)]

    def uuid4(self) -> uuid.UUID:
        return uuid.UUID(int=self.getrandbits(128), version=4)

    def code(self, length: int = 8) -> str:
        """Human-friendly random code (Crockford base32, no I/L/O/U)."""
        return "".join(CROCKFORD[self.randrange(32)] for _ in range(length))

    def money(self, low: float, high: float) -> Decimal:
        return Decimal(str(self.uniform(low, high))).quantize(CENT, ROUND_HALF_UP)

    def between(self, start: datetime, end: datetime) -> datetime:
        if end <= start:
            return start
        span = (end - start).total_seconds()
        return start + timedelta(seconds=self.random() * span)

    def digits(self, n: int) -> str:
        return "".join(str(self.randrange(10)) for _ in range(n))


def make_faker(locale: str, seed: int, *labels: object) -> Faker:
    """A Faker for ``locale`` with its own deterministic seed.

    Building a Faker costs a few milliseconds, so callers keep one instance per
    (locale, label) instead of creating one per row.
    """
    fake = Faker(locale)
    fake.seed_instance(derive_seed(seed, "faker", locale, *labels))
    return fake


def money(value: Decimal | float | int | str) -> Decimal:
    """Round to cents, half-up (what payment systems do)."""
    return Decimal(str(value)).quantize(CENT, ROUND_HALF_UP)


def cumulative(weights: Sequence[float]) -> list[float]:
    out: list[float] = []
    total = 0.0
    for w in weights:
        total += w
        out.append(total)
    return out


def zipf_weights(n: int, s: float = 1.07) -> list[float]:
    """Popularity weights: a few hot items, a long tail."""
    return [1.0 / ((i + 1) ** s) for i in range(n)]
