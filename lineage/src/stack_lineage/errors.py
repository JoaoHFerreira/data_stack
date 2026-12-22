"""The two ways an answer can be missing: a bad request, or a question the inputs cannot settle."""

from __future__ import annotations


class LineageError(Exception):
    """The request cannot be served: a missing file, an invalid job, an unreadable dataset."""


class UnresolvedError(Exception):
    """The origin of something cannot be proven. Its message is the reason shown for ``unknown``."""
