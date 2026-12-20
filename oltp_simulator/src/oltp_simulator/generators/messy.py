"""Controlled, documented data-quality issues ("messiness").

Silver curation is developed against these, so every kind of mess is listed in
README.md ("Intentional data-quality issues") and is applied with a rate from
``seed.messiness`` (default 0.05) using the caller's seeded RNG -- never to
business keys (sku, order_number, ids), which must stay joinable across databases.
"""

from __future__ import annotations

import unicodedata

from oltp_simulator.rng import Rand


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def ascii_slug(text: str, sep: str = ".") -> str:
    out = []
    for ch in strip_accents(text).lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != sep:
            out.append(sep)
    return "".join(out).strip(sep)


def case_variant(rng: Rand, text: str) -> str:
    """UPPER, lower or Title variant that differs from the input when possible."""
    options = [v for v in (text.upper(), text.lower(), text.title()) if v != text]
    return rng.pick(options) if options else text


def whitespace_variant(rng: Rand, text: str) -> str:
    return rng.pick((f"{text} ", f" {text}", f"{text}  ", text.replace(" ", "  ", 1) if " " in text else f"{text} "))


class Messifier:
    """Applies one kind of mess with probability ``rate`` per call."""

    def __init__(self, rng: Rand, rate: float) -> None:
        self.rng = rng
        self.rate = rate

    def hit(self, factor: float = 1.0) -> bool:
        return self.rate > 0 and self.rng.random() < self.rate * factor

    def text(self, value: str | None, factor: float = 1.0) -> str | None:
        """Free text: case variation and/or stray whitespace."""
        if value is None or not self.hit(factor):
            return value
        kind = self.rng.randrange(3)
        if kind == 0:
            return case_variant(self.rng, value)
        if kind == 1:
            return whitespace_variant(self.rng, value)
        return whitespace_variant(self.rng, case_variant(self.rng, value))

    def city(self, value: str, factor: float = 1.0) -> str:
        """'São Paulo' -> 'SAO PAULO' | 'sao paulo ' | 'Sao Paulo' | 'são paulo'."""
        if not self.hit(factor):
            return value
        kind = self.rng.randrange(4)
        if kind == 0:
            return strip_accents(value).upper()
        if kind == 1:
            return strip_accents(value).lower() + " "
        if kind == 2:
            return strip_accents(value)
        return value.lower()

    def email(self, value: str, factor: float = 1.0) -> str:
        """Capitalised local part and/or stray whitespace: 'Ana.Souza@Gmail.com '."""
        if not self.hit(factor):
            return value
        return email_variant(self.rng, value)

    def postal_code(self, value: str, factor: float = 1.0) -> str:
        """Drop or add the separator: '01310-100' <-> '01310100'."""
        if not self.hit(factor):
            return value
        return value.replace("-", "") if "-" in value else value

    def maybe_none(self, value: object, p: float) -> object:
        """Optional field: NULL with probability ``p`` (not scaled by the rate)."""
        return None if self.rng.random() < p else value


def email_variant(rng: Rand, email: str) -> str:
    """A variant that differs from ``email`` only by case/whitespace (always different)."""
    local, _, domain = email.partition("@")
    kind = rng.randrange(3)
    if kind == 0:
        local = ".".join(p[:1].upper() + p[1:] for p in local.split("."))
        domain = domain[:1].upper() + domain[1:]
    elif kind == 1:
        local = local.upper()
    out = f"{local}@{domain}"
    if out == email or rng.chance(0.4):
        out = whitespace_variant(rng, out)
    return out if out != email else email + " "


def tax_id_variant(rng: Rand, tax_id: str) -> str:
    """Punctuation dropped: '123.456.789-09' -> '12345678909'."""
    return "".join(ch for ch in tax_id if ch.isdigit()) if rng.chance(0.5) else tax_id
