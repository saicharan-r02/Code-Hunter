"""Project toolkit: commands real Git does not have, for the questions a team actually asks.

    todo       what is left unfinished in the code (TODO / FIXME / HACK ...), and who wrote it
    tree       the project laid out as a tree, with change markers and sizes
    changelog  release notes written from your commit messages (conventional commits)
    release    pick the next version number, write the notes, tag it
    recap      what did I (or we) do this week
    hotspots   which files change most, and who knows them
"""

from __future__ import annotations

import datetime
import json
import os
import re
import time
from collections import Counter, defaultdict

from .commands import _change_rows, _status, _walk_history, open_repo, rel_paths, short
from .errors import GitError
from .history import ancestors, commits_between, topo_order
from .objects import hash_bytes, split_ident
from .repo import Repository
from .util import err, out, quote_path

UTC = datetime.timezone.utc


# ------------------------------------------------------------------ helpers
def now() -> float:
    """The current time; CODEHUNTER_NOW=<unix seconds> pins it (used by the tests)."""
    pinned = os.environ.get("CODEHUNTER_NOW")
    return float(pinned) if pinned else time.time()


def ago(ts: float, at: float | None = None) -> str:
    seconds = int((at if at is not None else now()) - ts)
    if seconds < 90:
        return "just now"
    minutes, hours, days = seconds // 60, seconds // 3600, seconds // 86400
    if hours < 1:
        return f"{minutes} minutes ago"
    if days < 1:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


def parse_since(text: str, at: float | None = None) -> float:
    """'3 days ago', '2 weeks', 'yesterday', 'last month', '2026-11-01' -> unix time."""
    at = at if at is not None else now()
    t = text.strip().lower()
    midnight = lambda ts: datetime.datetime.fromtimestamp(ts, UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if t == "today":
        return midnight(at)
    if t == "yesterday":
        return midnight(at) - 86400
    t = {"last week": "1 week", "last month": "1 month", "last year": "1 year"}.get(t, t)
    m = re.fullmatch(r"(\d+)\s*(minute|hour|day|week|month|year)s?(?:\s+ago)?", t)
    if m:
        unit = {"minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2592000, "year": 31536000}[m.group(2)]
        return at - int(m.group(1)) * unit
    if t.startswith("@") and t[1:].isdigit():
        return float(t[1:])
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[ t](\d{2}):(\d{2})(?::(\d{2}))?\s*(z|[+-]\d{4})?", t)
    if m:                                                    # an exact moment, e.g. 2026-11-01 12:00:00 +0530
        base = datetime.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4) or '00'}")
        zone = m.group(5) or "+0000"
        offset = 0 if zone == "z" else (1 if zone[0] == "+" else -1) * (int(zone[1:3]) * 3600 + int(zone[3:]) * 60)
        return base.replace(tzinfo=UTC).timestamp() - offset
    try:
        return datetime.datetime.combine(datetime.date.fromisoformat(t), datetime.time(), UTC).timestamp()
    except ValueError:
        raise GitError(f"cannot understand the date '{text}' (try '3 days ago', 'yesterday' or 2026-11-01)") from None


def human_size(n: float) -> str:
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"


def _day(ts: int, tz: str = "+0000") -> str:
    from .pretty import _when
    return _when(ts, tz).strftime("%Y-%m-%d")


def _read_text_file(path: str, limit: int = 1_000_000) -> bytes | None:
    try:
        with open(path, "rb") as f:
            data = f.read(limit + 1)
    except OSError:
        return None
    return None if len(data) > limit or b"\0" in data[:8000] else data


# --------------------------------------------------------------------- todo
TAGS = ("TODO", "FIXME", "HACK", "XXX", "BUG")
_LEADER = r"(?:#|//|/\*|\*|--|;|<!--|%|\"\"\"|''')"
_SKIP_NAMES = re.compile(r"(?:-lock\.json|\.lock|\.min\.(?:js|css)|\.map|\.svg|\.ipynb)$")


def find_todos(repo: Repository, tags=TAGS, only: list[str] | None = None) -> list[dict]:
    alternatives = "|".join(re.escape(t) for t in tags)
    pattern = re.compile(rf"{_LEADER}.*?\b({alternatives})\b(?:\(([^)]*)\))?[:\s-]*(.*)$")
    items = []
    for path in sorted(repo.load_index().entries):
        if only and not any(path == o or path.startswith(o.rstrip("/") + "/") for o in only):
            continue
        if _SKIP_NAMES.search(path):
            continue
        data = _read_text_file(repo.abs_path(path))
        if data is None:
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            m = pattern.search(line)
            if m:
                text = re.sub(r"\s*(\*/|-->|\"\"\"|''')\s*$", "", m.group(3)).strip()
                items.append({"path": path, "line": n, "tag": m.group(1), "owner": m.group(2) or "", "text": text})
    return items


def _attach_blame(repo: Repository, items: list[dict]) -> None:
    from .blame import Blamer
    head = repo.head_sha()
    blamer = Blamer(repo) if head else None
    cache: dict[str, list | None] = {}
    for item in items:
        path = item["path"]
        if path not in cache:
            cache[path] = None
            data = _read_text_file(repo.abs_path(path))
            flat = repo.head_flat()
            if blamer and path in flat and data is not None and flat[path][1] == hash_bytes("blob", data):
                cache[path] = blamer.blame(head, path)         # only trustworthy when the file is unmodified
        owners = cache[path]
        if owners is None:
            item["blame"] = None
            continue
        sha, _ = owners[item["line"] - 1]
        c = repo.read_commit(sha)
        name, _email, ts, _tz = split_ident(c.author)
        item["blame"] = {"author": name, "when": ago(ts), "commit": sha[:7]}


def cmd_todo(args) -> int:
    repo = open_repo()
    tags = tuple(t.upper() for t in args.tag) if args.tag else TAGS
    only = rel_paths(repo, args.paths) if args.paths else None
    items = find_todos(repo, tags, only)
    if args.blame:
        _attach_blame(repo, items)
    if args.json:
        out(json.dumps(items, indent=2))
    elif not items:
        out(f"No {'/'.join(tags)} markers found.")
    else:
        if not args.summary:
            width = max(len(f"{i['path']}:{i['line']}") for i in items)
            label_width = max(len(i["tag"] + (f"({i['owner']})" if i["owner"] else "")) for i in items)
            for i in items:
                label = i["tag"] + (f"({i['owner']})" if i["owner"] else "")
                who = ""
                if args.blame:
                    b = i.get("blame")
                    who = f"   — {b['author']}, {b['when']}" if b else "   — uncommitted"
                out(f"{quote_path(i['path'] + ':' + str(i['line'])):<{width}}  {label:<{label_width}}  {i['text']}{who}")
            out()
        counts = Counter(i["tag"] for i in items)
        files = Counter(i["path"] for i in items)
        out(f"{len(items)} item{'s' if len(items) != 1 else ''} in {len(files)} file{'s' if len(files) != 1 else ''}: "
            + ", ".join(f"{n} {t}" for t, n in counts.most_common()))
        if args.summary:
            for path, n in files.most_common(5):
                out(f"  {n:>4}  {quote_path(path)}")
    if args.max is not None and len(items) > args.max:
        err(f"error: {len(items)} markers found, the limit is {args.max}")
        return 1
    return 0


# --------------------------------------------------------------------- tree
def cmd_tree(args) -> int:
    repo = open_repo()
    index = repo.load_index()
    staged, unstaged, untracked, unmerged = _status(repo)
    marks: dict[str, str] = {}
    for p in index.entries:
        marks[p] = ("U" if p in unmerged else "A" if staged.get(p) == "A" else
                    "D" if "D" in (unstaged.get(p), staged.get(p)) else
                    "M" if (unstaged.get(p) or staged.get(p)) else "")
    paths = {p: index.entries[p].size for p in index.entries}
    if args.all:
        for p in repo.walk_untracked(index, collapse=False):
            marks[p] = "?"
            paths[p] = 0
    for p in paths:
        try:
            paths[p] = os.lstat(repo.abs_path(p)).st_size
        except OSError:
            pass
    root_prefix = ""
    if args.path:
        root_prefix = rel_paths(repo, [args.path])[0].strip("/")
        if root_prefix == ".":
            root_prefix = ""
    root: dict = {}
    for p, size in paths.items():
        if root_prefix and not (p == root_prefix or p.startswith(root_prefix + "/")):
            continue
        rel = p[len(root_prefix):].lstrip("/") if root_prefix else p
        node = root
        parts = rel.split("/")
        for d in parts[:-1]:
            node = node.setdefault(d + "/", {})
        node[parts[-1]] = (size, marks.get(p, ""))

    def total(node) -> tuple[int, int, int]:                  # (bytes, files, changed)
        if isinstance(node, tuple):
            return node[0], 1, 1 if node[1] else 0
        b = f = c = 0
        for child in node.values():
            cb, cf, cc = total(child)
            b, f, c = b + cb, f + cf, c + cc
        return b, f, c

    def label(name: str, node) -> str:
        size, files, changed = total(node)
        if isinstance(node, tuple):
            text = f"{quote_path(name)}"
            if node[1] and args.status:
                text += f"  {node[1]}"
            if args.sizes:
                text += f"  ({human_size(size)})"
            return text
        text = quote_path(name)
        extra = []
        if args.sizes:
            extra.append(human_size(size))
        extra.append(f"{files} file{'s' if files != 1 else ''}")
        if args.status and changed:
            extra.append(f"{changed} changed")
        return f"{text}  ({', '.join(extra)})"

    def render(node: dict, prefix: str, depth: int) -> None:
        entries = sorted(node.items(), key=lambda kv: (not kv[0].endswith("/"), kv[0].lower()))
        for i, (name, child) in enumerate(entries):
            last = i == len(entries) - 1
            out(f"{prefix}{'└── ' if last else '├── '}{label(name, child)}")
            if isinstance(child, dict) and not (args.level and depth >= args.level):
                render(child, prefix + ("    " if last else "│   "), depth + 1)

    title = (root_prefix.rsplit("/", 1)[-1] if root_prefix else os.path.basename(repo.work_tree.rstrip("/"))) or "."
    b, f, c = total(root)
    out(f"{title}/")
    render(root, "", 1)
    out(f"\n{f} file{'s' if f != 1 else ''}" + (f", {human_size(b)}" if args.sizes else "")
        + (f", {c} changed" if args.status and c else ""))
    return 0


# ---------------------------------------------------------------- changelog
_CC = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<desc>\S.*)$")
GROUPS = [("breaking", "Breaking changes"), ("feat", "Features"), ("fix", "Bug fixes"), ("perf", "Performance"),
          ("refactor", "Refactoring"), ("docs", "Documentation"), ("test", "Tests"), ("build", "Build and CI"),
          ("chore", "Chores"), ("revert", "Reverts"), ("other", "Other changes")]
_TYPE_GROUP = {"feat": "feat", "feature": "feat", "fix": "fix", "bugfix": "fix", "perf": "perf",
               "refactor": "refactor", "docs": "docs", "doc": "docs", "test": "test", "tests": "test",
               "build": "build", "ci": "build", "chore": "chore", "style": "chore", "deps": "chore",
               "revert": "revert"}


def classify(subject: str, body: str = "") -> dict:
    """Read a commit message the conventional-commits way."""
    m = _CC.match(subject)
    breaking_note = re.search(r"(?m)^BREAKING[ -]CHANGE:\s*(.+)$", body)
    if m and m.group("type").lower() in _TYPE_GROUP:
        group = _TYPE_GROUP[m.group("type").lower()]
        return {"group": group, "scope": m.group("scope") or "", "text": m.group("desc").strip(),
                "breaking": bool(m.group("bang") or breaking_note), "note": breaking_note.group(1) if breaking_note else "",
                "conventional": True}
    return {"group": "other", "scope": "", "text": subject.strip(), "breaking": bool(breaking_note),
            "note": breaking_note.group(1) if breaking_note else "", "conventional": False}


def _entries(repo: Repository, shas: list[str], merges: bool) -> list[dict]:
    rows = []
    for sha in reversed(shas):                               # newest first
        c = repo.read_commit(sha)
        if len(c.parents) > 1 and not merges:
            continue
        info = classify(c.subject, c.message.split("\n", 1)[1] if "\n" in c.message else "")
        info.update(sha=sha, ts=split_ident(c.committer)[2])
        rows.append(info)
    return rows


def render_section(heading: str, entries: list[dict], hashes: bool = True) -> tuple[str, str]:
    """(heading line, body) for one release. The body has '### Group' blocks of bullet points."""
    by_group: dict[str, list[dict]] = defaultdict(list)
    for e in entries:
        by_group["breaking" if e["breaking"] else e["group"]].append(e)
    blocks = []
    for key, title in GROUPS:
        rows = by_group.get(key)
        if not rows:
            continue
        lines = [f"### {title}", ""]
        for e in rows:
            scope = f"**{e['scope']}:** " if e["scope"] else ""
            lines.append(f"- {scope}{e['text']}" + (f" ({short(e['sha'])})" if hashes else ""))
            if e["note"] and key == "breaking":
                lines.append(f"  - {e['note']}")
        blocks.append("\n".join(lines))
    return f"## {heading}", "\n\n".join(blocks) if blocks else "_No notable changes._"


def tag_table(repo: Repository) -> list[tuple[str, str, int]]:
    """[(tag name, commit it points at, commit time)] for every tag that reaches a commit."""
    rows = []
    for ref, sha in repo.list_refs("refs/tags/").items():
        try:
            commit = repo.peel(sha, "commit")
        except GitError:
            continue
        rows.append((ref[len("refs/tags/"):], commit, split_ident(repo.read_commit(commit).committer)[2]))
    return rows


def nearest_tag(repo: Repository, head: str) -> tuple[str, str] | None:
    """The tag whose commit is the fewest commits behind ``head`` (what `describe` would name)."""
    mine = ancestors(repo, head)
    best = None
    for name, commit, _ts in tag_table(repo):
        if commit in mine:
            depth = len(mine - ancestors(repo, commit))
            if best is None or (depth, name) < (best[0], best[1]):
                best = (depth, name, commit)
    return (best[1], best[2]) if best else None


def section_for_range(repo: Repository, exclude: str | None, include: str, heading: str, hashes: bool,
                      merges: bool) -> tuple[str, str, list[dict]]:
    shas = commits_between(repo, exclude, include) if exclude else topo_order(repo, ancestors(repo, include))
    entries = _entries(repo, shas, merges)
    date = _day(max((e["ts"] for e in entries), default=split_ident(repo.read_commit(include).committer)[2]))
    head, body = render_section(f"{heading} ({date})", entries, hashes)
    return head, body, entries


def cmd_changelog(args) -> int:
    repo = open_repo()
    head = repo.resolve_commit(args.to or "HEAD")
    sections = []
    if args.all:
        tags = sorted((t for t in tag_table(repo) if t[1] in ancestors(repo, head)), key=lambda t: (-t[2], t[0]))
        if not tags or tags[0][1] != head:
            base = tags[0][1] if tags else None
            if base != head:
                h, b, _ = section_for_range(repo, base, head, args.version or "Unreleased", not args.no_hash, args.merges)
                sections.append(f"{h}\n\n{b}")
        for i, (name, commit, _ts) in enumerate(tags):
            older = tags[i + 1][1] if i + 1 < len(tags) else None
            h, b, _ = section_for_range(repo, older, commit, name, not args.no_hash, args.merges)
            sections.append(f"{h}\n\n{b}")
        text = "# Changelog\n\n" + "\n\n".join(sections) + "\n"
    else:
        if args.since_rev:
            base = repo.resolve_commit(args.since_rev)
        else:
            nearest = nearest_tag(repo, head)
            base = nearest[1] if nearest else None
        if base == head:
            raise GitError("nothing to write: there are no commits after " + (args.since_rev or "the latest tag"))
        h, b, _ = section_for_range(repo, base, head, args.version or "Unreleased", not args.no_hash, args.merges)
        text = f"{h}\n\n{b}\n"
    if args.output:
        with open(args.output, "w", newline="\n", encoding="utf-8") as f:
            f.write(text)
        out(f"Wrote {args.output}")
    else:
        out(text, end="")
    return 0


# ------------------------------------------------------------------ release
_SEMVER = re.compile(r"^(?P<prefix>\D*?)(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")   # v1.2.3, 1.2.3, release-1.2.3


def latest_release(repo: Repository, head: str):
    """(prefix, (major, minor, patch), tag name, commit) of the highest stable semver tag behind ``head``."""
    mine = ancestors(repo, head)
    best = None
    for name, commit, _ts in tag_table(repo):
        m = _SEMVER.match(name)
        if m and commit in mine:
            version = (int(m["major"]), int(m["minor"]), int(m["patch"]))
            if best is None or version > best[1]:
                best = (m["prefix"], version, name, commit)
    return best


def bump(version: tuple[int, int, int], kind: str) -> tuple[int, int, int]:
    major, minor, patch = version
    return {"major": (major + 1, 0, 0), "minor": (major, minor + 1, 0), "patch": (major, minor, patch + 1)}[kind]


def cmd_release(args) -> int:
    repo = open_repo()
    head = repo.head_sha()
    if not head:
        raise GitError("nothing to release: there are no commits yet")
    last = latest_release(repo, head)
    base = last[3] if last else None
    shas = commits_between(repo, base, head) if base else topo_order(repo, ancestors(repo, head))
    entries = _entries(repo, shas, merges=False)
    if not entries:
        raise GitError(f"nothing to release: no new commits since {last[2] if last else 'the start'}")
    breaking = any(e["breaking"] for e in entries)
    feats = sum(1 for e in entries if e["group"] == "feat")
    fixes = sum(1 for e in entries if e["group"] == "fix")
    kind = args.bump if args.bump != "auto" else ("major" if breaking else "minor" if feats else "patch")
    prefix = args.prefix if args.prefix is not None else (last[0] if last else "v")
    if args.version:
        m = _SEMVER.match(args.version if args.version[0].isdigit() else args.version.lstrip("vV"))
        if not m:
            raise GitError(f"'{args.version}' is not a version like 1.4.0")
        new = (int(m["major"]), int(m["minor"]), int(m["patch"]))
        why = "explicit version"
    elif last is None:
        new = (0, 1, 0) if args.bump == "auto" else bump((0, 0, 0), kind)
        why = "first release"
    else:
        new = bump(last[1], kind)
        parts = []
        if breaking:
            parts.append("breaking changes")
        if feats:
            parts.append(f"{feats} feature{'s' if feats != 1 else ''}")
        if fixes:
            parts.append(f"{fixes} fix{'es' if fixes != 1 else ''}")
        why = f"{kind} bump" + (f": {', '.join(parts)}" if args.bump == "auto" and parts else "")
    version = ".".join(map(str, new))
    tag = prefix + version
    if repo.read_ref(f"refs/tags/{tag}"):
        raise GitError(f"tag '{tag}' already exists")
    date = _day(max(e["ts"] for e in entries))
    heading, body = render_section(f"{version} ({date})", entries, hashes=not args.no_hash)
    out(f"Next version: {tag}  ({why}{f', since {last[2]}' if last else ''})")
    if args.dry_run:
        out(f"\n{heading}\n\n{body}")
        return 0

    staged, unstaged, _untracked, unmerged = _status(repo)
    if (staged or unstaged or unmerged) and not args.allow_dirty:
        raise GitError("you have uncommitted changes; commit or stash them first (or use --allow-dirty)")
    target = head
    if args.changelog:
        if staged:
            raise GitError("--changelog commits CHANGELOG changes on their own, but you have other staged changes")
        rel = rel_paths(repo, [args.changelog])[0]
        path = repo.abs_path(rel)
        existing = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                existing = f.read()
        section = f"{heading}\n\n{body}\n"
        if existing.startswith("# "):
            title, _, rest = existing.partition("\n")
            text = f"{title}\n\n{section}\n{rest.lstrip(chr(10))}"
        else:
            text = f"# Changelog\n\n{section}" + (f"\n{existing}" if existing else "")
        with open(path, "w", newline="\n", encoding="utf-8") as f:
            f.write(text)
        index = repo.load_index()
        index.add(repo.entry_for_file(rel))
        repo.save_index(index)
        subject = f"chore(release): {tag}"
        target = repo.create_commit(repo.write_tree_from_flat(index.flat()), [head], subject)
        repo.set_head_to(target, f"commit: {subject}")
        out(f"  commit {short(target)}  {subject}")
    message = f"Release {tag}\n\n{body}\n"
    tag_obj = repo.objects.write("tag", (f"object {target}\ntype commit\ntag {tag}\ntagger {repo.identity('committer')}\n\n"
                                         + message).encode("utf-8", "surrogateescape"))
    repo.update_ref(f"refs/tags/{tag}", tag_obj)
    out(f"  tag    {tag}  (annotated, at {short(target)})")
    out("Next: hunt push --tags")
    return 0


# -------------------------------------------------------------------- recap
def _matches_author(commit, wanted: str) -> bool:
    name, email, _ts, _tz = split_ident(commit.author)
    w = wanted.lower()
    return w in name.lower() or w in email.lower()


def cmd_recap(args) -> int:
    repo = open_repo()
    head = repo.head_sha()
    if not head:
        raise GitError("no commits yet")
    at = now()
    since = parse_since(args.since, at)
    who = None if args.everyone else (args.author or split_ident(repo.identity("author"))[1])
    days: dict[str, list] = defaultdict(list)
    for sha, c in _walk_history(repo, head):
        ts = split_ident(c.author)[2]
        if len(c.parents) > 1 or ts < since or (who and not _matches_author(c, who)):
            continue
        base = repo.flatten_tree(repo.read_commit(c.parents[0]).tree) if c.parents else {}
        rows = _change_rows(repo, base, repo.flatten_tree(c.tree))
        author, _email, _ts, tz = split_ident(c.author)
        days[_day(ts, tz)].append((sha, c.subject, author, rows, ts, tz))
    label = "everyone" if not who else who
    out(f"Recap for {label} since {_day(int(since))}")
    if not days:
        out("\nNo commits in that period.")
        return 0
    commits = ins = dels = 0
    touched: set[str] = set()
    from .pretty import _when
    for day in sorted(days, reverse=True):
        items = days[day]
        d_ins = sum(r[1] for it in items for r in it[3])
        d_del = sum(r[2] for it in items for r in it[3])
        weekday = _when(items[0][4], items[0][5]).strftime("%a")
        out(f"\n{weekday} {day}  ·  {len(items)} commit{'s' if len(items) != 1 else ''}, +{d_ins} −{d_del}")
        for sha, subject, author, rows, _ts, _tz in items:
            ci, cd = sum(r[1] for r in rows), sum(r[2] for r in rows)
            by = f"  [{author}]" if args.everyone else ""
            out(f"  {short(sha)}  {subject}{by}" + (f"   (+{ci} −{cd})" if not args.brief else ""))
            touched |= {r[0] for r in rows}
        commits += len(items)
        ins += d_ins
        dels += d_del
    out(f"\n{commits} commit{'s' if commits != 1 else ''}, +{ins} −{dels}, {len(touched)} file{'s' if len(touched) != 1 else ''} touched")
    return 0


# ----------------------------------------------------------------- hotspots
def changed_paths(repo: Repository, old_tree: str | None, new_tree: str | None, prefix: str = ""):
    """Paths whose content differs between two trees; only subtrees that differ are opened."""
    a = {e.name: e for e in repo.read_tree(old_tree)} if old_tree else {}
    b = {e.name: e for e in repo.read_tree(new_tree)} if new_tree else {}
    for name in sorted(a.keys() | b.keys()):
        x, y = a.get(name), b.get(name)
        if x and y and x.sha == y.sha and x.mode == y.mode:
            continue
        path = prefix + name
        x_tree, y_tree = bool(x and x.is_tree), bool(y and y.is_tree)
        if x_tree or y_tree:
            yield from changed_paths(repo, x.sha if x_tree else None, y.sha if y_tree else None, path + "/")
        if (x and not x_tree) or (y and not y_tree):
            yield path


def cmd_hotspots(args) -> int:
    repo = open_repo()
    head = repo.head_sha()
    if not head:
        raise GitError("no commits yet")
    since = parse_since(args.since) if args.since else None
    only = rel_paths(repo, args.paths) if args.paths else None
    commits: Counter = Counter()
    authors: dict[str, set] = defaultdict(set)
    last: dict[str, int] = {}
    for _sha, c in _walk_history(repo, head):
        ts = split_ident(c.committer)[2]
        if since is not None and ts < since:
            continue
        if len(c.parents) > 1:
            continue
        parent_tree = repo.read_commit(c.parents[0]).tree if c.parents else None
        email = split_ident(c.author)[1].lower()
        for path in changed_paths(repo, parent_tree, c.tree):
            if only and not any(path == o or path.startswith(o.rstrip("/") + "/") for o in only):
                continue
            commits[path] += 1
            authors[path].add(email)
            last[path] = max(last.get(path, 0), ts)
    exists = repo.head_flat()
    ranked = [p for p, _ in sorted(commits.items(), key=lambda kv: (-kv[1], -len(authors[kv[0]]), kv[0])) if p in exists]
    ranked = ranked[:args.top]
    if not ranked:
        out("No file history in that range.")
        return 0
    owners: dict[str, str] = {}
    if args.owners:
        from .blame import Blamer
        blamer = Blamer(repo)
        for path in ranked:
            try:
                lines = blamer.blame(head, path)
            except GitError:
                continue
            tally = Counter(split_ident(repo.read_commit(sha).author)[0] for sha, _ in lines)
            if tally:
                name, n = tally.most_common(1)[0]
                owners[path] = f"{name} {round(100 * n / sum(tally.values()))}%"
    width = max(len(quote_path(p)) for p in ranked)
    at = now()
    out(f"{'commits':>7} {'authors':>7}  {'last change':<14} {'file':<{width}}  notes")
    for p in ranked:
        n_auth = len(authors[p])
        notes = []
        if n_auth == 1 and commits[p] >= 3:
            notes.append("single author")
        if n_auth >= 4:
            notes.append("many hands")
        if args.owners and p in owners:
            notes.append(f"owner: {owners[p]}")
        out(f"{commits[p]:>7} {n_auth:>7}  {ago(last[p], at):<14} {quote_path(p):<{width}}  {', '.join(notes)}")
    return 0
