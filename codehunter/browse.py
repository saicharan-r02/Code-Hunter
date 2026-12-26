from __future__ import annotations

import difflib
import heapq
import threading
from collections import OrderedDict

from . import analysis
from .diff import is_binary, split_lines
from .errors import GitError
from .hosting import SHA_RE
from .objects import parse_tag
from .repo import Repository

MAX_VIEW_BYTES = 400_000            # a bigger file is cut off on the page
MAX_README_BYTES = 100_000
MAX_DIFF_BYTES = 250_000            # a bigger file is listed in a commit without its lines
MAX_DIFF_FILES = 100
MAX_CHECK_FILES = 1500              # a bigger project is browsed without code checks
MAX_CHECK_BYTES = 8_000_000
MAX_LAST_WALK = 300                 # how far back to look for "last changed by" in a folder listing
PAGE_SIZE = 30
MAX_MAP_FILES = 1500
MAX_MAP_MARKS = 40               # findings per file that the map places on their lines                # the 3D map draws at most this many files

_checks: OrderedDict = OrderedDict()        # (repository folder, tree) -> findings
_checks_lock = threading.Lock()
_lines: OrderedDict = OrderedDict()         # file content id -> number of lines (a content never changes)


def resolve(repo: Repository, ref: str) -> tuple[str, str]:
    if not ref:
        head = repo.head_ref()
        branches = repo.list_refs("refs/heads/")
        if head in branches:
            return branches[head], head[len("refs/heads/"):]
        if not branches:
            raise GitError("this repository is empty")
        first = sorted(branches)[0]
        return branches[first], first[len("refs/heads/"):]
    branches = repo.list_refs("refs/heads/")
    if "refs/heads/" + ref in branches:
        return branches["refs/heads/" + ref], ref
    tags = repo.list_refs("refs/tags/")
    if "refs/tags/" + ref in tags:
        return _peel(repo, tags["refs/tags/" + ref]), ref
    if SHA_RE.match(ref) and repo.objects.exists(ref) and repo.objects.read(ref)[0] == "commit":
        return ref, ref[:7]
    raise GitError(f"'{ref}' not found: it is not a branch, a tag or a commit of this repository")


def _peel(repo: Repository, sha: str) -> str:
    for _ in range(10):
        kind, data = repo.objects.read(sha)
        if kind == "commit":
            return sha
        if kind != "tag":
            break
        sha = parse_tag(data)[0]
    raise GitError("that tag does not point at a commit")


def _who(line: str) -> tuple[str, int]:
    try:
        when = int(line.rsplit(" ", 2)[-2])
    except (ValueError, IndexError):
        when = 0
    return line.split("<")[0].strip(), when


def _summary(repo: Repository, sha: str) -> dict:
    commit = repo.read_commit(sha)
    author, when = _who(commit.author)
    return {"sha": sha, "subject": commit.subject, "author": author, "time": when, "parents": commit.parents}


def _split(path: str) -> list[str]:
    return [p for p in path.split("/") if p]


def _find(repo: Repository, tree_sha: str, parts: list[str]):
    entry = None
    for index, part in enumerate(parts):
        if index and not entry.is_tree:
            return None
        inside = tree_sha if not index else entry.sha
        entry = next((e for e in repo.read_tree(inside) if e.name == part), None)
        if entry is None:
            return None
    return entry


def _listing(repo: Repository, tree_sha: str, parts: list[str]) -> dict[str, tuple[str, str]] | None:
    if parts:
        entry = _find(repo, tree_sha, parts)
        if entry is None or not entry.is_tree:
            return None
        tree_sha = entry.sha
    return {e.name: (e.mode, e.sha) for e in repo.read_tree(tree_sha)}


def _last_changes(repo: Repository, tip: str, parts: list[str], names: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    sha, now = tip, dict(names)
    for _ in range(MAX_LAST_WALK):
        commit = repo.read_commit(sha)
        parent = commit.parents[0] if commit.parents else None
        before = (_listing(repo, repo.read_commit(parent).tree, parts) or {}) if parent else {}
        changed = [n for n in names if n not in found and now.get(n) != before.get(n)]
        if changed:
            info = _summary(repo, sha)
            for name in changed:
                found[name] = {"sha": sha, "subject": info["subject"], "time": info["time"]}
        if not parent or len(found) == len(names):
            break
        sha, now = parent, before
    return found


def _text_of(data: bytes, limit: int) -> tuple[str, bool]:
    return analysis.decode_source(data[:limit]), len(data) > limit


def tree(repo: Repository, ref: str, path: str = "") -> dict:
    tip, label = resolve(repo, ref)
    parts = _split(path)
    root = repo.read_commit(tip).tree
    names = _listing(repo, root, parts)
    if names is None:
        raise GitError(f"folder '{path}' not found in {label}")
    last = _last_changes(repo, tip, parts, names)
    entries = []
    for name, (mode, _sha) in names.items():
        kind = "folder" if mode == "40000" else "link-to-repository" if mode == "160000" else "file"
        entries.append({"name": name, "type": kind, "last": last.get(name)})
    entries.sort(key=lambda e: (e["type"] != "folder", e["name"].lower()))
    readme = None
    for name, (mode, sha) in sorted(names.items()):
        if mode in ("100644", "100755") and name.lower() in ("readme.md", "readme.txt", "readme"):
            data = repo.objects.read(sha)[1]
            if not is_binary(data):
                text, cut = _text_of(data, MAX_README_BYTES)
                readme = {"name": name, "text": text, "truncated": cut}
                break
    return {"ref": label, "path": "/".join(parts), "commit": _summary(repo, tip), "entries": entries, "readme": readme}


def file(repo: Repository, ref: str, path: str) -> dict:
    tip, label = resolve(repo, ref)
    parts = _split(path)
    root = repo.read_commit(tip).tree
    entry = _find(repo, root, parts) if parts else None
    if entry is None or entry.is_tree or entry.mode == "160000":
        raise GitError(f"file '{path}' not found in {label}")
    data = repo.objects.read(entry.sha)[1]
    clean = "/".join(parts)
    out = {"ref": label, "path": clean, "size": len(data), "binary": is_binary(data), "text": "", "truncated": False,
           "findings": [], "checked": False}
    if not out["binary"]:
        out["text"], out["truncated"] = _text_of(data, MAX_VIEW_BYTES)
        if analysis.language_of(clean) is not None:
            found = check(repo, root)
            out["checked"] = found is not None
            out["findings"] = [f for f in found or [] if f["path"] == clean]
    return out


def _line_count(repo: Repository, sha: str) -> int:
    with _checks_lock:
        if sha in _lines:
            return _lines[sha]
    data = repo.objects.read(sha)[1]
    count = 0 if is_binary(data) else data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    with _checks_lock:
        _lines[sha] = count
        while len(_lines) > 20_000:
            _lines.popitem(last=False)
    return count


def overview(repo: Repository, ref: str) -> dict:
    tip, label = resolve(repo, ref)
    this = repo.read_commit(tip)
    flat = repo.flatten_tree(this.tree)
    before = repo.flatten_tree(repo.read_commit(this.parents[0]).tree) if this.parents else {}
    found = check(repo, this.tree)
    kinds: dict[str, dict[str, int]] = {}
    marks: dict[str, list] = {}
    for f in found or []:
        per = kinds.setdefault(f["path"], {})
        per[f["kind"]] = per.get(f["kind"], 0) + 1
        if len(marks.setdefault(f["path"], [])) < MAX_MAP_MARKS:
            marks[f["path"]].append([f["line"], f["kind"]])
    files = []
    for path in sorted(flat)[:MAX_MAP_FILES]:
        mode, sha = flat[path]
        if mode == "160000":
            continue
        changed = "" if before.get(path) == flat[path] else "changed" if path in before else "added"
        files.append({"path": path, "lines": _line_count(repo, sha), "findings": kinds.get(path, {}), "changed": changed,
                      "marks": marks.get(path, []), "object": sha[:7]})
    return {"ref": label, "commit": _summary(repo, tip), "files": files, "total": len(flat), "checked": found is not None,
            "removed": sorted(set(before) - set(flat))}


def check(repo: Repository, tree_sha: str) -> list[dict] | None:
    key = (repo.git_dir, tree_sha)
    with _checks_lock:
        if key in _checks:
            _checks.move_to_end(key)
            return _checks[key]
    wanted = [(path, sha) for path, (mode, sha) in sorted(repo.flatten_tree(tree_sha).items())
              if mode in ("100644", "100755") and analysis.language_of(path) is not None]
    found: list[dict] | None = None
    if len(wanted) <= MAX_CHECK_FILES:
        files, total = {}, 0
        for path, sha in wanted:
            data = repo.objects.read(sha)[1]
            if len(data) > analysis.MAX_FILE_BYTES:
                continue
            total += len(data)
            if total > MAX_CHECK_BYTES:
                break
            files[path] = data
        if total <= MAX_CHECK_BYTES:
            found = _analyse(files)
    with _checks_lock:
        _checks[key] = found
        while len(_checks) > 16:
            _checks.popitem(last=False)
    return found


def _analyse(files: dict[str, bytes]) -> list[dict]:
    facts, found = {}, []
    for path, data in files.items():
        try:
            one = analysis.analyze(path, data)
        except (RecursionError, ValueError, MemoryError):   # one odd file must not break the page
            continue
        if one is None:
            continue
        facts[path] = one
        if one.get("parse_error"):
            found.append({"kind": "syntax-error", "path": path, "line": 0, "name": "", "confidence": "high",
                          "message": f"this file cannot be read as Python: {one['parse_error']}"})
        found.extend(analysis.file_findings(path, one))
    found.extend(analysis.dead_functions(facts))
    keep = ("kind", "path", "line", "name", "confidence", "message")
    return sorted(({k: f[k] for k in keep} for f in found), key=lambda f: (f["path"], f["line"]))


def _introduced(new: list[dict], old: list[dict]) -> list[dict]:
    have: dict[tuple, int] = {}
    for f in old:
        key = (f["kind"], f["path"], f["name"])
        have[key] = have.get(key, 0) + 1
    out = []
    for f in new:
        key = (f["kind"], f["path"], f["name"])
        if have.get(key):
            have[key] -= 1
        else:
            out.append(f)
    return out


def commits(repo: Repository, ref: str, skip: int = 0) -> dict:
    tip, label = resolve(repo, ref)
    skip = max(0, skip)
    seen = {tip}
    queue: list[tuple[int, int, str]] = []
    order = 0

    def push(sha: str) -> None:
        nonlocal order
        order += 1
        heapq.heappush(queue, (-_who(repo.read_commit(sha).committer)[1], order, sha))

    push(tip)
    page, count = [], 0
    while queue and len(page) < PAGE_SIZE:
        sha = heapq.heappop(queue)[2]
        info = _summary(repo, sha)
        if count >= skip:
            page.append(info)
        count += 1
        for parent in info["parents"]:
            if parent not in seen:
                seen.add(parent)
                push(parent)
    return {"ref": label, "commits": page, "next": skip + len(page) if queue else None}


def _hunks(old: bytes, new: bytes) -> tuple[list[dict], int, int]:
    a = split_lines(old.decode("utf-8", "replace"))
    b = split_lines(new.decode("utf-8", "replace"))
    hunks, added, removed = [], 0, 0
    for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(3):
        first, last = group[0], group[-1]
        lines = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines += [{"t": " ", "old": i1 + k + 1, "new": j1 + k + 1, "text": a[i1 + k].rstrip("\n")} for k in range(i2 - i1)]
                continue
            lines += [{"t": "-", "old": i + 1, "new": None, "text": a[i].rstrip("\n")} for i in range(i1, i2)]
            lines += [{"t": "+", "old": None, "new": j + 1, "text": b[j].rstrip("\n")} for j in range(j1, j2)]
            removed += i2 - i1
            added += j2 - j1
        hunks.append({"header": f"lines {first[3] + 1} to {max(last[4], first[3] + 1)}", "lines": lines})
    return hunks, added, removed


def commit(repo: Repository, sha: str) -> dict:
    sha, _ = resolve(repo, sha)
    this = repo.read_commit(sha)
    parent = this.parents[0] if this.parents else None
    parent_tree = repo.read_commit(parent).tree if parent else None
    new = repo.flatten_tree(this.tree)
    old = repo.flatten_tree(parent_tree) if parent_tree else {}
    changed = [p for p in sorted(old.keys() | new.keys()) if old.get(p) != new.get(p)]

    def content(side: dict, path: str) -> bytes:
        if path not in side:
            return b""
        mode, blob = side[path]
        if mode == "160000":
            return f"Subproject commit {blob}\n".encode()
        return repo.objects.read(blob)[1]

    files = []
    for path in changed[:MAX_DIFF_FILES]:
        a, b = content(old, path), content(new, path)
        entry = {"path": path, "status": "added" if path not in old else "deleted" if path not in new else "changed",
                 "binary": is_binary(a) or is_binary(b), "too_big": max(len(a), len(b)) > MAX_DIFF_BYTES,
                 "added": 0, "removed": 0, "hunks": []}
        if not entry["binary"] and not entry["too_big"]:
            entry["hunks"], entry["added"], entry["removed"] = _hunks(a, b)
        files.append(entry)

    after = check(repo, this.tree)
    before = check(repo, parent_tree) if parent_tree else []
    checked = after is not None and before is not None
    info = _summary(repo, sha)
    info.update({"message": this.message.rstrip("\n"), "files": files, "files_changed": len(changed), "checked": checked,
                 "introduced": _introduced(after, before) if checked else [],
                 "fixed": _introduced(before, after) if checked else []})
    return info
