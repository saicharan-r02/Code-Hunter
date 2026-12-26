
from __future__ import annotations

import os

from . import analysis, indexer

MAX_FILES = 150                 # Bound commit-time analysis.
SHOW = 8


def enabled(repo) -> bool:
    if os.environ.get("CODEHUNTER_NO_REVIEW"):
        return False
    return (repo.config.get("codehunter.review") or "").strip().lower() not in ("off", "false", "0", "no")


def findings_in(files: dict[str, bytes]) -> list[dict]:
    found: list[dict] = []
    for path in sorted(files)[:MAX_FILES]:
        facts = analysis.analyze(path, files[path])
        if facts:
            found.extend(analysis.file_findings(path, facts))
    return found


def changed_in_commit(repo, base_flat: dict, flat: dict) -> dict[str, bytes]:
    paths = [p for p, entry in sorted(flat.items()) if base_flat.get(p) != entry and indexer.eligible(p, entry[0])]
    return {p: repo.objects.read(flat[p][1])[1] for p in paths[:MAX_FILES]}


def changed_in_worktree(repo, paths) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for p in sorted(paths):
        if len(files) >= MAX_FILES:
            break
        full = os.path.join(repo.work_tree, p)
        if indexer.eligible(p, "100644") and os.path.isfile(full) and not os.path.islink(full):
            with open(full, "rb") as f:
                files[p] = f.read()
    return files


def render(found: list[dict], checked: int, what: str) -> list[str]:
    if not found:
        return []
    found = sorted(found, key=lambda f: (f["path"], f["line"]))
    lines = [f"CodeHunter: {len(found)} finding{'s' if len(found) != 1 else ''} in {what}"]
    for f in found[:SHOW]:
        lines.append(f"  {f['path']}:{f['line']:<5} {f['kind']:<16} {f['message']}")
    if len(found) > SHOW:
        lines.append(f"  ... and {len(found) - SHOW} more")
    lines.append("  `hunt review` checks the whole project: dead functions, duplicated code and helper suggestions.")
    return lines


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def commit_lines(repo, base_flat: dict, flat: dict) -> list[str]:
    try:
        files = changed_in_commit(repo, base_flat, flat)
        return render(findings_in(files), len(files), f"the {_plural(len(files), 'file')} you changed")
    except Exception:
        return []


def status_lines(repo, paths) -> list[str]:
    try:
        files = changed_in_worktree(repo, paths)
        return render(findings_in(files), len(files), f"the {_plural(len(files), 'file')} you are changing")
    except Exception:
        return []
