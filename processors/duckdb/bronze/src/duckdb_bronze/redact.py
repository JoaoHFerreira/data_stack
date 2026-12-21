"""Keep secrets out of log lines and error messages."""

from __future__ import annotations

# Shorter values would blank unrelated text.
_MIN_SECRET_LENGTH = 3
_SECRETS: set[str] = set()


def register(value: str | None) -> None:
    """Remember a secret value so that :func:`redact` hides it."""
    if value and len(value) >= _MIN_SECRET_LENGTH:
        _SECRETS.add(value)


def redact(text: str) -> str:
    """Replace every registered secret in ``text`` with ``***``."""
    for secret in sorted(_SECRETS, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def clear() -> None:
    """Forget all secrets (used by tests)."""
    _SECRETS.clear()
