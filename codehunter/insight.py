"""``hunt stats``: a quick, readable dashboard for a repository."""

from __future__ import annotations

import collections
import datetime
import os

from .commands import _walk_history, open_repo, short
from .errors import GitError
from .objects import split_ident
from .util import out

_BAR = 28


def _bar(value: int, top: int) -> str:
    return "█" * max(1 if value else 0, round(_BAR * value / top)) if top else ""


def cmd_stats(args) -> int:
    repo = open_repo()
    head = repo.head_sha()
    if not head:
        raise GitError("this repository does not have any commits yet")

    authors: collections.Counter[str] = collections.Counter()
    weekdays = collections.Counter()
    stamps = []
    for _sha, commit in _walk_history(repo, head):
        name, _email, ts, tz = split_ident(commit.author)
        authors[name] += 1
        stamps.append(ts)
        weekdays[datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).weekday()] += 1

    kinds: collections.Counter[str] = collections.Counter()
    for sha in repo.objects.iter_shas():
        kinds[repo.objects.read(sha)[0]] += 1

    flat = repo.flatten_tree(repo.read_commit(head).tree)
    exts: collections.Counter[str] = collections.Counter()
    total_size = 0
    for path, (mode, sha) in flat.items():
        if mode == "160000":
            continue
        total_size += len(repo.objects.read(sha)[1])
        exts[os.path.splitext(path)[1].lower() or "(none)"] += 1

    day = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")
    out(f"{repo.work_tree}  ({repo.current_branch() or 'detached HEAD at ' + short(head)})")
    out(f"  {len(stamps)} commits by {len(authors)} contributor{'s' if len(authors) != 1 else ''}, "
        f"{day(min(stamps))} -> {day(max(stamps))}")
    out(f"  {len(flat)} files at HEAD, {total_size / 1024:.1f} KiB")
    out("  objects: " + ", ".join(f"{n} {k}{'s' if n != 1 else ''}"
                                  for k, n in sorted(kinds.items(), key=lambda kv: -kv[1])))
    out("\nTop contributors")
    top = authors.most_common(args.top)
    for name, n in top:
        out(f"  {n:>5}  {_bar(n, top[0][1]):<{_BAR}}  {name}")
    out("\nFile types at HEAD")
    top_ext = exts.most_common(args.top)
    for ext, n in top_ext:
        out(f"  {n:>5}  {_bar(n, top_ext[0][1]):<{_BAR}}  {ext}")
    out("\nCommits by weekday (UTC)")
    busiest = max(weekdays.values())
    for d, label in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]):
        out(f"  {label}  {weekdays[d]:>5}  {_bar(weekdays[d], busiest)}")
    return 0
