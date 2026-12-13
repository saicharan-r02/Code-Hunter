"""Unified diffs in git's ``diff --git`` format."""

from __future__ import annotations

import difflib
from typing import Callable, Iterator

ZERO = "0" * 7


class Version:
    """One side of a diff: a mode, an object id and lazily loaded content."""

    def __init__(self, mode: str, sha: str, loader: Callable[[], bytes]):
        self.mode = mode
        self.sha = sha
        self._loader = loader
        self._data: bytes | None = None

    @property
    def data(self) -> bytes:
        if self._data is None:
            self._data = self._loader()
        return self._data


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8000]


def split_lines(text: str) -> list[str]:
    """Split on '\\n' only (str.splitlines also splits on \\r, \\x0b, ...)."""
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])   # final line without a newline
    return lines


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def diff_file(path: str, old: Version | None, new: Version | None) -> str:
    """Render the diff for one path. ``old``/``new`` are None when absent."""
    out = [f"diff --git a/{path} b/{path}\n"]
    old_sha = old.sha[:7] if old else ZERO
    new_sha = new.sha[:7] if new else ZERO

    if old is None:
        out.append(f"new file mode {new.mode}\n")
    elif new is None:
        out.append(f"deleted file mode {old.mode}\n")
    elif old.mode != new.mode:
        out.append(f"old mode {old.mode}\nnew mode {new.mode}\n")

    same_content = old is not None and new is not None and old.sha == new.sha
    if same_content:
        return "".join(out)   # pure mode change: no index line, no hunks

    mode_note = f" {new.mode}" if (old and new and old.mode == new.mode) else ""
    out.append(f"index {old_sha}..{new_sha}{mode_note}\n")

    old_data = old.data if old else b""
    new_data = new.data if new else b""
    a_name = f"a/{path}" if old else "/dev/null"
    b_name = f"b/{path}" if new else "/dev/null"

    if is_binary(old_data) or is_binary(new_data):
        out.append(f"Binary files {a_name} and {b_name} differ\n")
        return "".join(out)

    a_lines = split_lines(_decode(old_data))
    b_lines = split_lines(_decode(new_data))
    body = list(difflib.unified_diff(a_lines, b_lines, a_name, b_name, n=3, lineterm="\n"))
    if not body:
        return "".join(out)   # e.g. both sides empty
    out.append(body[0])       # '--- a/path'
    out.append(body[1])       # '+++ b/path'
    for line in body[2:]:
        if line.startswith("@@"):
            out.append(line)
        elif line.endswith("\n"):
            out.append(line)
        else:                 # last line of a file with no trailing newline
            out.append(line + "\n\\ No newline at end of file\n")
    return "".join(out)


def diff_maps(old: dict[str, Version], new: dict[str, Version]) -> Iterator[str]:
    """Diff two {path: Version} snapshots, yielding one chunk per changed path."""
    for path in sorted(old.keys() | new.keys()):
        a, b = old.get(path), new.get(path)
        if a and b and a.sha == b.sha and a.mode == b.mode:
            continue
        yield diff_file(path, a, b)


def count_changes(old: Version | None, new: Version | None) -> tuple[int, int, bool]:
    """(inserted lines, deleted lines, is_binary) between two versions of a file."""
    a = old.data if old else b""
    b = new.data if new else b""
    if is_binary(a) or is_binary(b):
        return 0, 0, True
    sm = difflib.SequenceMatcher(None, split_lines(_decode(a)), split_lines(_decode(b)),
                                 autojunk=False)
    ins = dels = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            dels += i2 - i1
        if tag in ("replace", "insert"):
            ins += j2 - j1
    return ins, dels, False


def stat_lines(rows: list[tuple[str, int, int, bool]], width: int = 80) -> list[str]:
    """Render `git diff --stat` output (per-file bars plus the summary line)."""
    if not rows:
        return []
    name_w = max(len(p) for p, *_ in rows)
    max_change = max(i + d for _, i, d, _b in rows) or 1
    num_w = len(str(max_change))
    graph_w = max(width - name_w - num_w - 6, 10)
    lines = []
    for path, ins, dels, binary in rows:
        if binary:
            lines.append(f" {path.ljust(name_w)} | Bin")
            continue
        total = ins + dels
        if max_change > graph_w:             # same linear scaling git uses
            ins = 1 + ins * (graph_w - 1) // max_change if ins else 0
            dels = 1 + dels * (graph_w - 1) // max_change if dels else 0
        lines.append(f" {path.ljust(name_w)} | {str(total).rjust(num_w)} "
                     f"{'+' * ins}{'-' * dels}".rstrip())
    return lines + [summary_line(rows)]


def summary_line(rows: list[tuple[str, int, int, bool]]) -> str:
    ins = sum(r[1] for r in rows)
    dels = sum(r[2] for r in rows)
    text = f" {len(rows)} file{'s' if len(rows) != 1 else ''} changed"
    if ins or not dels:
        text += f", {ins} insertion{'s' if ins != 1 else ''}(+)"
    if dels or not ins:
        text += f", {dels} deletion{'s' if dels != 1 else ''}(-)"
    return text
