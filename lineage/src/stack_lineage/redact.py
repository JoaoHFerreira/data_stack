"""Nothing that is printed may carry a secret: an address in a job or in an error can hold one."""

from __future__ import annotations

import os
import re

HIDDEN = "***"
# The user and password before the host of an address, up to the last @: a password can hold one.
# And the value of a password in a connection string.
_IN_ADDRESS = re.compile(r"(?<=://)[^/\s\"']+(?=@)")
_ASSIGNED = re.compile(r"(?i)\b(password|passwd|pwd|secret_access_key|session_token)=[^\s;&\"'\\,]+")
_SHORTEST_SECRET = 8  # a shorter value is a placeholder of a test, and would hide ordinary words
_VARIABLES = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")


def redact(text: str) -> str:
    text = _ASSIGNED.sub(rf"\1={HIDDEN}", _IN_ADDRESS.sub(HIDDEN, text))
    for value in (os.environ.get(name, "").strip() for name in _VARIABLES):
        if len(value) >= _SHORTEST_SECRET:
            text = text.replace(value, HIDDEN)
    return text
