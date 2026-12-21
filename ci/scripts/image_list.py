#!/usr/bin/env python3
"""Print every image name declared in ci/components.toml (enabled components), one per line."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from registry import load

if __name__ == "__main__":
    for component in load().enabled():
        for image in component.images:
            print(image)
