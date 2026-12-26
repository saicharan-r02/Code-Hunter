
from __future__ import annotations

import datetime
import os
import sys
import time

_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def out(text: str = "", end: str = "\n") -> None:
    sys.stdout.buffer.write((text + end).encode("utf-8", "surrogateescape"))


def out_bytes(data: bytes) -> None:
    sys.stdout.buffer.write(data)


def err(text: str = "") -> None:
    sys.stderr.write(text + "\n")


def local_tz_offset(ts: int | None = None) -> int:
    t = time.localtime(ts if ts is not None else time.time())
    return t.tm_gmtoff or 0


def format_tz(offset_seconds: int) -> str:
    sign = "+" if offset_seconds >= 0 else "-"
    minutes = abs(offset_seconds) // 60
    return f"{sign}{minutes // 60:02d}{minutes % 60:02d}"


def parse_tz(tz: str) -> int:
    try:
        sign = -1 if tz[0] == "-" else 1
        return sign * (int(tz[1:3]) * 3600 + int(tz[3:5]) * 60)
    except (ValueError, IndexError):
        return 0


def format_date(timestamp: int, tz: str) -> str:
    # Match Git's identity timestamp format.
    zone = datetime.timezone(datetime.timedelta(seconds=parse_tz(tz)))
    dt = datetime.datetime.fromtimestamp(timestamp, zone)
    return (f"{_DAYS[dt.weekday()]} {_MONTHS[dt.month - 1]} {dt.day} "
            f"{dt:%H:%M:%S} {dt.year} {tz}")


_C_ESCAPES = {7: "\\a", 8: "\\b", 9: "\\t", 10: "\\n", 11: "\\v", 12: "\\f", 13: "\\r",
              34: '\\"', 92: "\\\\"}


def quote_path(path: str) -> str:
    # Match Git's C-quoting for control and non-ASCII path bytes.
    raw = os.fsencode(path)
    if not any(b < 0x20 or b == 0x7F or b >= 0x80 or b in (0x22, 0x5C) for b in raw):
        return path
    parts = []
    for b in raw:
        if b in _C_ESCAPES:
            parts.append(_C_ESCAPES[b])
        elif b < 0x20 or b >= 0x7F:
            parts.append(f"\\{b:03o}")
        else:
            parts.append(chr(b))
    return '"' + "".join(parts) + '"'
