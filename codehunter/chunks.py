"""Splitting source files into pieces worth remembering (the unit the vector memory stores and searches)."""

from __future__ import annotations

import ast
from dataclasses import dataclass

MIN_LINES = 4
MAX_LINES = 120
WINDOW = 40
STRIDE = 20


@dataclass
class Chunk:
    kind: str          # function | method | class | block
    name: str
    start: int         # 1-based, inclusive
    end: int
    text: str


def _windows(lines: list[str], offset: int = 0, label: str = "block") -> list[Chunk]:
    out = []
    n = len(lines)
    starts = list(range(0, max(n - WINDOW, 0) + 1, STRIDE)) or [0]
    if starts[-1] + WINDOW < n:
        starts.append(n - WINDOW)
    for s in starts:
        part = lines[s:s + WINDOW]
        if len([x for x in part if x.strip()]) >= MIN_LINES:
            out.append(Chunk("block", label, offset + s + 1, offset + s + len(part), "\n".join(part)))
    return out


def _python_chunks(text: str) -> list[Chunk] | None:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    lines = text.split("\n")
    out: list[Chunk] = []

    def add(kind: str, name: str, node: ast.AST) -> None:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        end = node.end_lineno or node.lineno
        body = lines[start - 1:end]
        if end - start + 1 > MAX_LINES:
            out.extend(Chunk(kind, name, c.start + start - 1, c.end + start - 1, c.text) for c in _windows(body, 0, name))
        elif end - start + 1 >= MIN_LINES:
            out.append(Chunk(kind, name, start, end, "\n".join(body)))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add("function", node.name, node)
        elif isinstance(node, ast.ClassDef):
            methods = [m for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
            for m in methods:
                add("method", f"{node.name}.{m.name}", m)
            if not methods:
                add("class", node.name, node)
    return out


def chunk_file(path: str, text: str) -> list[Chunk]:
    """Functions and methods for Python; overlapping 40-line windows for everything else."""
    if path.endswith(".py"):
        chunks = _python_chunks(text)
        if chunks is not None:
            return chunks
    return _windows(text.split("\n"))
