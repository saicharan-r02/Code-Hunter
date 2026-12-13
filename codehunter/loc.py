"""loc: how much code is in the project, by language.

    hunt loc              the committed files at HEAD
    hunt loc v1.0         ... as of a tag, branch or commit
    hunt loc --json       machine-readable

This is the "add your own command" example from GUIDE.md: one small file, one parser entry in main.py,
one test. Binary files are skipped; a line counts when it ends in a newline (or is the last line).
"""

from __future__ import annotations

import json
from collections import defaultdict

from .commands import open_repo
from .guard import is_text
from .util import out

LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".jsx": "JavaScript", ".java": "Java", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++",
    ".cs": "C#", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".kt": "Kotlin",
    ".sh": "Shell", ".bat": "Batch", ".cmd": "Batch", ".ps1": "PowerShell", ".html": "HTML", ".css": "CSS",
    ".scss": "CSS", ".json": "JSON", ".yml": "YAML", ".yaml": "YAML", ".toml": "TOML", ".md": "Markdown",
    ".txt": "Text", ".sql": "SQL", ".xml": "XML",
}
BY_NAME = {"Makefile": "Makefile", "Dockerfile": "Dockerfile", "LICENSE": "Text", "COPYING": "Text"}


def language(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if name in BY_NAME:
        return BY_NAME[name]
    dot = name.rfind(".")
    ext = name[dot:].lower() if dot > 0 else ""
    return LANGUAGES.get(ext, ext[1:].upper() if ext else "(no extension)")


def count_lines(data: bytes) -> tuple[int, int]:
    """(lines, blank lines) of a text file."""
    lines = data.decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return len(lines), sum(1 for line in lines if not line.strip())


def tally(repo, flat: dict) -> dict[str, list[int]]:
    """{language: [files, lines, blank]} for the text files in a flattened tree."""
    rows: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for path, (mode, sha) in flat.items():
        if mode == "160000":
            continue
        data = repo.objects.read(sha)[1]
        if not is_text(data):
            continue
        lines, blank = count_lines(data)
        row = rows[language(path)]
        row[0] += 1
        row[1] += lines
        row[2] += blank
    return rows


def cmd_loc(args) -> int:
    repo = open_repo()
    sha = repo.resolve_commit(args.rev or "HEAD")
    rows = tally(repo, repo.flatten_tree(repo.read_commit(sha).tree))
    ordered = sorted(rows.items(), key=lambda kv: (-kv[1][1], kv[0]))
    total = [sum(r[i] for r in rows.values()) for i in range(3)]
    if args.json:
        out(json.dumps({"languages": {k: {"files": v[0], "lines": v[1], "blank": v[2]} for k, v in ordered},
                        "total": {"files": total[0], "lines": total[1], "blank": total[2]}}, indent=2))
        return 0
    if not rows:
        out("No text files found.")
        return 0
    width = max(len("Language"), max(len(k) for k in rows))
    out(f"{'Language':<{width}}  {'Files':>5}  {'Lines':>7}  {'Blank':>6}  {'Share':>6}")
    for name, (files, lines, blank) in ordered:
        share = f"{100 * lines / total[1]:.1f}%" if total[1] else "-"
        out(f"{name:<{width}}  {files:>5}  {lines:>7}  {blank:>6}  {share:>6}")
    out(f"{'Total':<{width}}  {total[0]:>5}  {total[1]:>7}  {total[2]:>6}")
    return 0
