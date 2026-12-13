"""``log --format=...``: git's %-placeholders for printing a commit your own way.

  ids       %H full hash   %h short hash   %T tree   %t short tree   %P parents   %p short parents
  people    %an %ae name/email of the author     %cn %ce the same for the committer
  dates     %ad %ai %aI %at %as  author date (git default / "2023-11-14 22:13:20 +0000" / ISO 8601 /
            unix seconds / YYYY-MM-DD); %cd %ci %cI %ct %cs the same for the committer
  message   %s subject   %b body   %B whole message
  refs      %d " (HEAD -> main, tag: v1)"   %D the same without the parentheses
  misc      %n newline   %%  percent sign   %x41  the byte 0x41
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from .errors import GitError
from .objects import Commit, split_ident
from .util import format_date

_TOKEN = re.compile(r"%(?:(a|c)([netdiIs])|([HhTtPpsbBdDn%])|x([0-9a-fA-F]{2}))")


def _when(ts: int, tz: str) -> datetime:
    sign = -1 if tz.startswith("-") else 1
    offset = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * sign
    return datetime.fromtimestamp(ts, timezone(offset))


def _person_field(ident: str, who: str, kind: str) -> str:
    name, email, ts, tz = split_ident(ident)
    if kind == "n":
        return name
    if kind == "e":
        return email
    if kind == "t":
        return str(ts)
    if kind == "d":
        return format_date(ts, tz)
    when = _when(ts, tz)
    if kind == "i":
        return when.strftime("%Y-%m-%d %H:%M:%S ") + tz
    if kind == "I":
        return when.strftime("%Y-%m-%dT%H:%M:%S") + f"{tz[:3]}:{tz[3:]}"
    if kind == "s":
        return when.strftime("%Y-%m-%d")
    raise GitError(f"unsupported placeholder %{who}{kind}")


def _body(message: str) -> str:
    parts = message.strip("\n").split("\n", 1)
    return (parts[1].lstrip("\n") if len(parts) > 1 else "").rstrip("\n") + ("\n" if len(parts) > 1 else "")


def render(fmt: str, sha: str, commit: Commit, deco: dict[str, list[str]] | None = None) -> str:
    """Fill in one commit's placeholders."""
    names = (deco or {}).get(sha) or []

    def sub(m: re.Match) -> str:
        who, kind, simple, hexbyte = m.groups()
        if hexbyte:
            return chr(int(hexbyte, 16))
        if who:
            return _person_field(commit.author if who == "a" else commit.committer, who, kind)
        return {
            "H": sha, "h": sha[:7], "T": commit.tree, "t": commit.tree[:7],
            "P": " ".join(commit.parents), "p": " ".join(p[:7] for p in commit.parents),
            "s": commit.subject, "b": _body(commit.message),
            "B": commit.message if commit.message.endswith("\n") else commit.message + "\n",
            "d": f" ({', '.join(names)})" if names else "", "D": ", ".join(names),
            "n": "\n", "%": "%",
        }[simple]

    return _TOKEN.sub(sub, fmt)


def parse_pretty(value: str) -> str | None:
    """--pretty=<x> / --format=<x>: returns a template, or None for git's default "medium" layout."""
    for prefix in ("format:", "tformat:"):
        if value.startswith(prefix):
            return value[len(prefix):]
    if value == "oneline":
        return "%h %s"
    if value == "medium":
        return None
    if value in ("short", "full", "fuller", "reference", "email", "raw"):
        raise GitError(f"--pretty={value} is not supported here; use --pretty=format:'...'")
    return value                                       # --format="%h %s" without a prefix
