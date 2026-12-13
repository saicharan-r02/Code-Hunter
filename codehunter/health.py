"""health: a one-command checkup of a repository, with a score and things to fix.

    hunt health            the full checkup
    hunt health --quick    skip the scan of old history for large files
    hunt health --json     machine-readable (for CI)

Exit status is 1 when something is broken (✗): corrupt objects, committed secrets or
leftover merge-conflict markers. Warnings (!) never fail the run.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field

from . import guard
from .commands import _status, _walk_history, fsck, open_repo
from .history import is_ancestor
from .objects import parse_tree, split_ident
from .repo import Repository
from .toolkit import find_todos, human_size, now
from .util import out

BIG_FILE = 1024 * 1024
BIG_HISTORY = 5 * 1024 * 1024
STALE_DAYS = 90
MAIN_NAMES = {"main", "master", "trunk", "develop", "dev"}
_JUNK = ["__pycache__/*", "*/__pycache__/*", "*.pyc", ".DS_Store", "*/.DS_Store", "node_modules/*", "*/node_modules/*",
         ".env", ".env.*", "*/.env", "*.log", "Thumbs.db", ".idea/*", "*.swp"]
_JUNK_OK = {".env.example", ".env.sample", ".env.template"}
_MARKER_START = re.compile(r"(?m)^<<<<<<< ")
_MARKER_END = re.compile(r"(?m)^>>>>>>> ")

ICON = {"ok": "✓", "warn": "!", "fail": "✗", "info": "·"}


@dataclass
class Check:
    name: str
    status: str                     # ok | warn | fail | info
    summary: str
    details: list[str] = field(default_factory=list)
    penalty: int = 0


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def check_integrity(repo: Repository) -> Check:
    errors, _dangling, checked = fsck(repo)
    if errors:
        return Check("Integrity", "fail", f"{_plural(len(errors), 'problem')} in {_plural(checked, 'object')}",
                     errors[:5], 40)
    return Check("Integrity", "ok", f"{_plural(checked, 'object')} verified")


def check_project_files(repo: Repository, flat: dict) -> Check:
    top = {p.lower() for p in flat if "/" not in p}
    wanted = [("README", lambda n: n.startswith("readme"), 5),
              ("LICENSE", lambda n: n.startswith(("license", "licence", "copying")), 3),
              (".gitignore", lambda n: n == ".gitignore", 3)]
    missing = [(label, pts) for label, test, pts in wanted if not any(test(n) for n in top)]
    if not missing:
        return Check("Project files", "ok", "README, LICENSE and .gitignore are present")
    return Check("Project files", "warn", "missing: " + ", ".join(m for m, _ in missing), [], sum(p for _, p in missing))


def check_large_files(repo: Repository, flat: dict, quick: bool) -> Check:
    big, at_head = [], set()
    for path, (mode, sha) in flat.items():
        if mode == "160000":
            continue
        size = len(repo.objects.read(sha)[1])
        at_head.add(sha)
        if size > BIG_FILE:
            big.append((size, path))
    details = [f"{path}  {human_size(size)}" for size, path in sorted(big, reverse=True)[:5]]
    penalty = min(15, 5 * len(big))
    old = 0
    if not quick:
        seen: set[str] = set()
        for _sha, commit in _walk_history(repo, repo.head_sha()):
            stack = [commit.tree]
            while stack:
                for e in parse_tree(repo.objects.read(stack.pop())[1]):
                    if e.is_tree:
                        stack.append(e.sha)
                    elif e.mode != "160000" and e.sha not in seen:
                        seen.add(e.sha)
                        if e.sha not in at_head and len(repo.objects.read(e.sha)[1]) > BIG_HISTORY:
                            old += 1
        if old:
            details.append(f"{_plural(old, 'blob')} over {human_size(BIG_HISTORY)} in older history, no longer in the tree "
                           "(they still make every clone bigger)")
            penalty = min(15, penalty + 5)
    if not big and not old:
        return Check("Large files", "ok", f"nothing over {human_size(BIG_FILE)}" + ("" if quick else " (history checked too)"))
    return Check("Large files", "warn", f"{_plural(len(big), 'file')} over {human_size(BIG_FILE)} in the tree"
                 + (f", {_plural(old, 'more')} in history" if old else ""), details, penalty)


def check_conflict_markers(repo: Repository, flat: dict) -> Check:
    hits = []
    for path, (mode, sha) in sorted(flat.items()):
        if mode == "160000":
            continue
        data = repo.objects.read(sha)[1]
        if len(data) > guard.MAX_BYTES or not guard.is_text(data):
            continue
        text = data.decode("utf-8", "replace")
        if _MARKER_START.search(text) and _MARKER_END.search(text):
            hits.append(path)
    if not hits:
        return Check("Conflict markers", "ok", "none committed")
    return Check("Conflict markers", "fail", f"leftover merge markers in {_plural(len(hits), 'file')}", hits[:5],
                 min(30, 15 * len(hits)))


def check_secrets(repo: Repository) -> Check:
    found = guard.scan_index(repo)
    if not found:
        return Check("Secrets", "ok", "no keys, tokens or passwords found in tracked files")
    return Check("Secrets", "fail", f"{_plural(len(found), 'possible secret')} in tracked files",
                 [f.render().strip() for f in found[:5]] + ["fix: revoke/rotate it, remove it, see `hunt guard --history`"],
                 min(30, 15 * len(found)))


def check_junk(repo: Repository, flat: dict) -> Check:
    junk = []
    for path in sorted(flat):
        name = path.rsplit("/", 1)[-1]
        if name in _JUNK_OK:
            continue
        if any(fnmatch.fnmatch(path, pat) for pat in _JUNK) or repo.ignore.is_ignored(path, False):
            junk.append(path)
    if not junk:
        return Check("Tracked clutter", "ok", "nothing tracked that should be ignored")
    details = junk[:5] + ([f"... and {len(junk) - 5} more"] if len(junk) > 5 else [])
    details.append("fix: hunt rm --cached <file>, then add it to .gitignore")
    return Check("Tracked clutter", "warn", f"{_plural(len(junk), 'tracked file')} look like build output, caches or secrets "
                 "files", details, min(10, 5 * len(junk)))


def check_branches(repo: Repository) -> Check:
    head, current = repo.head_sha(), repo.current_branch()
    merged, stale = [], []
    at = now()
    for name, sha in sorted(repo.list_refs("refs/heads/").items()):
        branch = name[len("refs/heads/"):]
        if branch == current or branch in MAIN_NAMES:
            continue
        if is_ancestor(repo, sha, head):
            merged.append(branch)
        elif at - split_ident(repo.read_commit(sha).committer)[2] > STALE_DAYS * 86400:
            stale.append(branch)
    if not merged and not stale:
        return Check("Branches", "ok", "no leftover merged or stale branches")
    details = []
    if merged:
        details.append(f"already merged into {current or 'HEAD'}: {', '.join(merged)}  (hunt branch -d <name>)")
    if stale:
        details.append(f"untouched for {STALE_DAYS}+ days: {', '.join(stale)}")
    return Check("Branches", "warn", f"{len(merged) + len(stale)} branch(es) could be cleaned up", details,
                 min(5, len(merged) + len(stale)))


def check_work_tree(repo: Repository) -> Check:
    staged, unstaged, untracked, unmerged = _status(repo)
    parts = []
    for n, label in ((len(unmerged), "conflicted"), (len(staged), "staged"), (len(unstaged), "modified"),
                     (len(untracked), "untracked")):
        if n:
            parts.append(f"{n} {label}")
    return Check("Work tree", "info", ", ".join(parts) if parts else "clean")


def check_commit_style(repo: Repository) -> Check:
    from .toolkit import classify
    total = conventional = 0
    for _sha, c in _walk_history(repo, repo.head_sha()):
        if len(c.parents) > 1:
            continue
        total += 1
        conventional += classify(c.subject)["conventional"]
        if total >= 100:
            break
    pct = round(100 * conventional / total) if total else 0
    return Check("Commit messages", "info",
                 f"{pct}% of the last {_plural(total, 'commit')} follow `type: subject` (what `hunt changelog` reads)")


def check_todos(repo: Repository) -> Check:
    items = find_todos(repo)
    if len(items) > 50:
        return Check("Notes to self", "warn", f"{len(items)} TODO/FIXME markers (see `hunt todo --summary`)", [], 2)
    return Check("Notes to self", "info", f"{len(items)} TODO/FIXME markers" + (" (see `hunt todo`)" if items else ""))


def _safely(name: str, check) -> Check:
    """One broken check (say, a corrupt object it trips over) must not stop the others."""
    try:
        return check()
    except Exception as e:                                   # a checkup tool should report, not crash
        return Check(name, "fail", f"could not be checked: {type(e).__name__}: {e}", [], 10)


def run_checks(repo: Repository, quick: bool = False) -> list[Check]:
    try:
        flat = repo.head_flat()
    except Exception as e:
        flat = {}
        broken = Check("Latest commit", "fail", f"cannot be read: {e}", [], 20)
    else:
        broken = None
    checks = [
        ("Integrity", lambda: check_integrity(repo)),
        ("Project files", lambda: check_project_files(repo, flat)),
        ("Secrets", lambda: check_secrets(repo)),
        ("Conflict markers", lambda: check_conflict_markers(repo, flat)),
        ("Large files", lambda: check_large_files(repo, flat, quick)),
        ("Tracked clutter", lambda: check_junk(repo, flat)),
        ("Branches", lambda: check_branches(repo)),
        ("Work tree", lambda: check_work_tree(repo)),
        ("Commit messages", lambda: check_commit_style(repo)),
        ("Notes to self", lambda: check_todos(repo)),
    ]
    results = ([broken] if broken else []) + [_safely(name, fn) for name, fn in checks]
    return results


def score(checks: list[Check]) -> int:
    return max(0, 100 - sum(c.penalty for c in checks))


def rating(points: int) -> str:
    return ("excellent" if points >= 90 else "good" if points >= 75 else "needs attention" if points >= 50
            else "unhealthy")


def cmd_health(args) -> int:
    repo = open_repo()
    if not repo.head_sha():
        out("Nothing to check yet: this repository has no commits.")
        return 0
    checks = run_checks(repo, args.quick)
    points = score(checks)
    failed = any(c.status == "fail" for c in checks)
    if args.json:
        out(json.dumps({"score": points, "rating": rating(points), "ok": not failed,
                        "checks": [{"name": c.name, "status": c.status, "summary": c.summary, "details": c.details,
                                    "penalty": c.penalty} for c in checks]}, indent=2))
        return 1 if failed else 0
    out(f"hunt health — {repo.current_branch() or 'detached HEAD'}\n")
    width = max(len(c.name) for c in checks)
    for c in checks:
        out(f" {ICON[c.status]} {c.name:<{width}}  {c.summary}")
        for line in c.details:
            out(f"   {'':<{width}}  {line}")
    out(f"\nScore: {points}/100 ({rating(points)})")
    return 1 if failed else 0
