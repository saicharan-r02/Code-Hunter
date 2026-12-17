"""Minimal reader for git's INI-like config files."""

from __future__ import annotations

import os
import re

from .errors import GitError

_SECTION = re.compile(r'^\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\]|\\.)*)")?\s*\]\s*(.*)$')


class Config:
    def __init__(self):
        self.values: dict[str, str] = {}

    def load(self, path: str) -> "Config":
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return self
        section = ""
        for raw in text.split("\n"):
            line = raw.strip()
            if not line or line[0] in "#;":
                continue
            m = _SECTION.match(line)
            if m:
                name, sub = m.group(1).lower(), m.group(2)
                section = f"{name}.{sub}" if sub is not None else name
                continue
            if not section:
                continue
            key, eq, value = line.partition("=")
            value = value.strip() if eq else "true"
            if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                value = value[1:-1]
            self.values[f"{section}.{key.strip().lower()}"] = value
        return self

    def get(self, key: str, default: str | None = None) -> str | None:
        parts = key.split(".")
        parts[0] = parts[0].lower()
        parts[-1] = parts[-1].lower()
        return self.values.get(".".join(parts), default)


def _split_key(key: str) -> tuple[str, str | None, str]:
    """'remote.origin.url' -> ('remote', 'origin', 'url'); 'user.name' -> ('user', None, 'name')."""
    parts = key.split(".")
    if len(parts) < 2 or not parts[0] or not parts[-1]:
        raise GitError(f"key does not contain a section: {key}")
    sub = ".".join(parts[1:-1]) if len(parts) > 2 else None
    return parts[0].lower(), sub, parts[-1].lower()


def _header_matches(line: str, section: str, sub: str | None) -> bool:
    m = _SECTION.match(line.strip())
    return bool(m) and m.group(1).lower() == section and (m.group(2) == sub)


def _quote(value: str) -> str:
    if value != value.strip() or any(c in value for c in "#;\""):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def set_value(path: str, key: str, value: str) -> None:
    """Set ``key`` in the config file at ``path`` (created if missing), keeping
    the rest of the file - comments and ordering included - untouched."""
    section, sub, name = _split_key(key)
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().split("\n")
        if lines and lines[-1] == "":
            lines.pop()
    except FileNotFoundError:
        lines = []
    start = next((i for i, l in enumerate(lines) if _header_matches(l, section, sub)), None)
    new_line = f"\t{name} = {_quote(value)}"
    if start is None:
        header = f'[{section} "{sub}"]' if sub is not None else f"[{section}]"
        lines += [header, new_line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if _SECTION.match(lines[i].strip())),
                   len(lines))
        for i in range(start + 1, end):
            k = lines[i].strip().partition("=")[0].strip().lower()
            if k == name:
                lines[i] = new_line
                break
        else:
            lines.insert(end, new_line)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="\n", encoding="utf-8", errors="surrogateescape") as f:
        f.write("\n".join(lines) + "\n")


def unset_value(path: str, key: str) -> bool:
    """Remove ``key`` from the file. Returns False if it wasn't there."""
    section, sub, name = _split_key(key)
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        return False
    start = next((i for i, l in enumerate(lines) if _header_matches(l, section, sub)), None)
    if start is None:
        return False
    end = next((i for i in range(start + 1, len(lines)) if _SECTION.match(lines[i].strip())),
               len(lines))
    for i in range(start + 1, end):
        if lines[i].strip().partition("=")[0].strip().lower() == name:
            del lines[i]
            with open(path, "w", newline="\n", encoding="utf-8", errors="surrogateescape") as f:
                f.write("\n".join(lines))
            return True
    return False


def global_config_path() -> str:
    """hunt's own per-user settings file, ~/.huntconfig. It is the only per-user file hunt reads or writes, so
    `hunt config --global` never changes the ~/.gitconfig that real git uses.
    (With CODEHUNTER_REPO_DIR=.git, the CodeCrafters/compat mode, it stays ~/.gitconfig as before.)"""
    name = ".gitconfig" if os.environ.get("CODEHUNTER_REPO_DIR", "").strip() == ".git" else ".huntconfig"
    return os.path.join(os.path.expanduser("~"), name)


def load_config(git_dir: str) -> Config:
    """The per-user config first, then the repository's (which wins)."""
    cfg = Config()
    cfg.load(global_config_path())
    cfg.load(os.path.join(git_dir, "config"))
    return cfg


def remove_section(path: str, section: str, sub: str | None = None) -> bool:
    """Delete a whole ``[section "sub"]`` block. Returns False if it wasn't there."""
    section = section.lower()
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        return False
    start = next((i for i, l in enumerate(lines) if _header_matches(l, section, sub)), None)
    if start is None:
        return False
    end = next((i for i in range(start + 1, len(lines)) if _SECTION.match(lines[i].strip())),
               len(lines))
    del lines[start:end]
    with open(path, "w", newline="\n", encoding="utf-8", errors="surrogateescape") as f:
        f.write("\n".join(lines))
    return True
