
from __future__ import annotations

import os
import sys

_enabled = bool(os.environ.get("CODEHUNTER_EXPLAIN"))


def enable() -> None:
    global _enabled
    _enabled = True


def explain(message: str) -> None:
    if not _enabled:
        return
    if sys.stderr.isatty():
        sys.stderr.write(f"\x1b[2;36m  ↳ {message}\x1b[0m\n")
    else:
        sys.stderr.write(f"  -> {message}\n")
