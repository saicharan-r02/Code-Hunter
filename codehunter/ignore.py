
from __future__ import annotations

import os
import re


def _glob_to_regex(pattern: str) -> str:
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                at_start = i == 0 or pattern[i - 1] == "/"
                if at_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")          # Match at any depth.
                    i = j + 1
                    continue
                if at_start and j == n:
                    out.append(".*")                # Match every descendant.
                    i = j
                    continue
                out.append("[^/]*")                 # Embedded ** acts like *.
                i = j
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))            # Treat an unmatched [ literally.
            else:
                body = pattern[i + 1:j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        elif c == "\\" and i + 1 < n:
            i += 1
            out.append(re.escape(pattern[i]))
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


class _Rule:
    __slots__ = ("regex", "negate", "dir_only", "anchored")

    def __init__(self, line: str):
        self.negate = line.startswith("!")
        if self.negate:
            line = line[1:]
        self.dir_only = line.endswith("/")
        line = line.rstrip("/")
        self.anchored = "/" in line
        line = line.lstrip("/")
        self.regex = re.compile(_glob_to_regex(line), re.DOTALL)

    def matches(self, rel: str, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        target = rel if self.anchored else rel.rsplit("/", 1)[-1]
        return self.regex.fullmatch(target) is not None


def _parse(text: str) -> list[_Rule]:
    rules = []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if line.endswith("\\ "):          # Preserve escaped trailing spaces.
            line = line[:-2] + " "
        else:
            line = line.rstrip(" ")
        if not line or line.startswith("#"):
            continue
        if line.startswith("\\#") or line.startswith("\\!"):
            line = line[1:]
        try:
            rules.append(_Rule(line))
        except re.error:
            continue
    return rules


class Ignore:
    def __init__(self, work_tree: str):
        self.work_tree = work_tree
        self._cache: dict[str, list[_Rule]] = {}

    def _rules(self, rel_dir: str) -> list[_Rule]:
        if rel_dir not in self._cache:
            # .huntignore comes last so its rules can override .gitignore.
            rules: list[_Rule] = []
            for name in (".gitignore", ".huntignore"):
                try:
                    with open(os.path.join(self.work_tree, rel_dir, name), encoding="utf-8", errors="surrogateescape") as f:
                        rules += _parse(f.read())
                except OSError:
                    pass
            self._cache[rel_dir] = rules
        return self._cache[rel_dir]

    def _excluded_here(self, rel: str, is_dir: bool) -> bool:
        result = False
        parts = rel.split("/")
        for depth in range(len(parts)):
            base = "/".join(parts[:depth])
            sub = "/".join(parts[depth:])
            for rule in self._rules(base):
                if rule.matches(sub, is_dir):
                    result = not rule.negate
        return result

    def is_ignored(self, rel: str, is_dir: bool = False) -> bool:
        parts = rel.split("/")
        for i in range(len(parts)):
            sub = "/".join(parts[:i + 1])
            if self._excluded_here(sub, True if i < len(parts) - 1 else is_dir):
                return True
        return False
