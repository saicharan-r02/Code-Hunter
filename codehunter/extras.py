"""More everyday commands: reflog, mv, clean, shortlog, describe, grep.
Each one is checked against real git in tests (tests/test_extras.py)."""

from __future__ import annotations

import dataclasses
import os
import re
import shutil

from .commands import _walk_history, open_repo, rel_paths, short
from .errors import GitError
from .history import ancestors
from .objects import split_ident
from .repo import is_dotgit, validate_path
from .util import out, out_bytes, quote_path


# ------------------------------------------------------------------- reflog
def cmd_reflog(args) -> int:
    """Where HEAD (or a branch) has been: git's safety net for "I lost my commit"."""
    repo = open_repo()
    items = [a for a in args.items if a != "show"]
    name = repo.reflog_name(items[0] if items else "HEAD")
    label = name[len("refs/heads/"):] if name.startswith("refs/heads/") else \
        name[len("refs/"):] if name.startswith("refs/") else name
    for i, (_old, new, _who, msg) in enumerate(reversed(repo.read_reflog(name))):
        if args.max_count is not None and i >= args.max_count:
            break
        out(f"{short(new)} {label}@{{{i}}}: {msg}")
    return 0


# ----------------------------------------------------------------------- mv
def cmd_mv(args) -> int:
    """Rename or move tracked files; the index follows. Unstaged edits stay unstaged."""
    repo = open_repo()
    index = repo.load_index()
    *raw_srcs, raw_dst = args.paths
    if not raw_srcs:
        raise GitError("usage: hunt mv <source>... <destination>")
    srcs, dst = rel_paths(repo, raw_srcs), rel_paths(repo, [raw_dst])[0]
    dst_is_dir = os.path.isdir(repo.abs_path(dst)) if dst else True
    if len(srcs) > 1 and not dst_is_dir:
        raise GitError(f"destination '{raw_dst}' is not a directory")
    moves: list[tuple[str, str]] = []
    for raw, src in zip(raw_srcs, srcs):
        hits = sorted(p for p in index.entries if p == src or p.startswith(src + "/"))
        if not src or not hits:
            raise GitError(f"not under version control, source={raw}, destination={raw_dst}")
        if not os.path.lexists(repo.abs_path(src)):
            raise GitError(f"bad source, source={raw}, destination={raw_dst}")
        base = (f"{dst}/" if dst else "") + os.path.basename(src) if dst_is_dir else dst
        moves += [(p, base + p[len(src):]) for p in hits]
    moving = {old for old, _ in moves}
    for old, new in moves:
        validate_path(new)
        if (new in index.entries or os.path.lexists(repo.abs_path(new))) and new not in moving and not args.force:
            raise GitError(f"destination exists, source={old}, destination={new}")
    if args.dry_run:
        for old, new in moves:
            out(f"Checking rename of '{old}' to '{new}'")
        return 0
    for old, new in moves:
        target = repo._safe_target(new)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.replace(repo.abs_path(old), target)
        repo._prune_empty_dirs(old)
        if args.verbose:
            out(f"Renaming {old} to {new}")
    entries = {old: index.entries[old] for old, _ in moves}
    for old, _ in moves:
        index.remove(old)
    for old, new in moves:
        index.add(dataclasses.replace(entries[old], path=new))
    repo.save_index(index)
    return 0


# -------------------------------------------------------------------- clean
def _clean_candidates(repo, index, include_ignored: bool):
    """Untracked paths git clean would consider: files, plus whole untracked directories ('dir/')."""
    tracked_dirs = index.tracked_dirs()

    def has_ignored(rel_dir: str) -> bool:
        for e in sorted(os.scandir(repo.abs_path(rel_dir)), key=lambda x: x.name):
            rel = f"{rel_dir}/{e.name}"
            is_dir = e.is_dir(follow_symlinks=False)
            if repo.ignore.is_ignored(rel, is_dir) or (is_dir and has_ignored(rel)):
                return True
        return False

    def walk(rel_dir: str):
        base = repo.abs_path(rel_dir) if rel_dir else repo.work_tree
        for e in sorted(os.scandir(base), key=lambda x: x.name):
            if is_dotgit(e.name):
                continue
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            is_dir = e.is_dir(follow_symlinks=False)
            if not include_ignored and repo.ignore.is_ignored(rel, is_dir):
                continue
            if is_dir:
                if rel in tracked_dirs:
                    yield from walk(rel)
                elif not include_ignored and has_ignored(rel):
                    yield from walk(rel)               # keep the ignored files: clean the rest one by one
                else:
                    yield rel + "/"
            elif rel not in index.entries and rel not in index.conflicts:
                yield rel

    yield from walk("")


def cmd_clean(args) -> int:
    """Delete untracked files. Refuses to do anything without -f (or -n to just look)."""
    repo = open_repo()
    if not (args.force or args.dry_run):
        raise GitError("clean.requireForce defaults to true and neither -n nor -f given; refusing to clean")
    index = repo.load_index()
    prefixes = rel_paths(repo, args.paths) if args.paths else []
    for path in _clean_candidates(repo, index, args.ignored):
        is_dir = path.endswith("/")
        if is_dir and not args.directories:
            continue
        bare = path.rstrip("/")
        if prefixes and not any(x == "" or bare == x or bare.startswith(x + "/") for x in prefixes):
            continue
        verb = "Would remove" if args.dry_run else "Removing"
        if not args.quiet or args.dry_run:
            out(f"{verb} {quote_path(path)}")
        if args.dry_run:
            continue
        full = repo.abs_path(bare)
        if is_dir:
            shutil.rmtree(full)
        else:
            os.unlink(full)
            repo._prune_empty_dirs(bare)
    return 0


# ---------------------------------------------------------------- shortlog
def cmd_shortlog(args) -> int:
    """Who did what: commits grouped by author (summary with -s, busiest first with -n)."""
    repo = open_repo()
    start = repo.resolve_commit(args.rev or "HEAD")
    groups: dict[str, list[str]] = {}
    for _sha, commit in _walk_history(repo, start):
        name, email, _ts, _tz = split_ident(commit.author)
        who = f"{name} <{email}>" if args.email else name
        groups.setdefault(who, []).append(commit.subject)
    order = sorted(groups.items(), key=(lambda kv: (-len(kv[1]), kv[0])) if args.numbered else (lambda kv: kv[0]))
    for who, subjects in order:
        if args.summary:
            out(f"{len(subjects):6}\t{who}")
        else:
            out(f"{who} ({len(subjects)}):")
            for subject in reversed(subjects):           # oldest first, like git
                out(f"      {subject}")
            out()
    return 0


# ----------------------------------------------------------------- describe
def cmd_describe(args) -> int:
    """Name a commit after the nearest tag: v1.2-5-g1a2b3c4 (5 commits after v1.2)."""
    repo = open_repo()
    target = repo.resolve_commit(args.rev or "HEAD")
    tags: dict[str, list[tuple[bool, int, str]]] = {}       # commit -> [(annotated, tagger time, name)]
    for ref, sha in repo.list_refs("refs/tags/").items():
        kind = repo.objects.read(sha)[0]
        if kind != "tag" and not args.tags:
            continue
        try:
            commit = repo.peel(sha, "commit")
        except GitError:
            continue
        when = _tagger_time(repo.objects.read(sha)[1]) if kind == "tag" else 0
        tags.setdefault(commit, []).append((kind == "tag", when, ref[len("refs/tags/"):]))
    mine = ancestors(repo, target)
    best = None
    for commit_sha, _commit in _walk_history(repo, target):      # nearest-in-time first; ties keep the first found
        if commit_sha in tags:
            depth = len(mine - ancestors(repo, commit_sha))
            if best is None or depth < best[0]:
                best = (depth, commit_sha)
    abbrev = max(4, args.abbrev)
    suffix = "-dirty" if args.dirty and _is_dirty(repo) else ""
    if best is None:
        if args.always:
            out(target[:abbrev] + suffix)
            return 0
        raise GitError("No names found, cannot describe anything.")
    depth, commit = best
    annotated, _when, name = sorted(tags[commit], key=lambda t: (not t[0], -t[1], t[2]))[0]
    if depth == 0 and not args.long:
        out(name + suffix)
    else:
        out(f"{name}-{depth}-g{target[:abbrev]}{suffix}")
    return 0


def _tagger_time(tag_object: bytes) -> int:
    for line in tag_object.split(b"\n\n", 1)[0].decode("utf-8", "replace").split("\n"):
        if line.startswith("tagger "):
            return split_ident(line[len("tagger "):])[2]
    return 0


def _is_dirty(repo) -> bool:
    from .commands import _status
    staged, unstaged, _untracked, unmerged = _status(repo)
    return bool(staged or unstaged or unmerged)


# --------------------------------------------------------------------- grep
def cmd_grep(args) -> int:
    """Search tracked files for a pattern (regular expression, like grep -E)."""
    repo = open_repo()
    flags = re.IGNORECASE if args.ignore_case else 0
    pattern = re.escape(args.pattern) if args.fixed else args.pattern
    if args.word:
        pattern = rf"\b(?:{pattern})\b"
    try:
        rx = re.compile(pattern.encode("utf-8", "surrogateescape"), flags)
    except re.error as e:
        raise GitError(f"invalid regular expression: {e}")
    prefixes = rel_paths(repo, args.paths) if args.paths else []
    rev = args.rev
    if rev:
        try:
            source = repo.flatten_tree(repo.resolve_tree(rev))
            label = rev + ":"
        except GitError:                                   # not a revision: it was a path
            prefixes = rel_paths(repo, [rev] + args.paths)
            rev, source, label = None, None, ""
    if not rev:
        source, label = None, ""
    index = repo.load_index()
    files = sorted(source if source is not None else index.entries, key=os.fsencode)
    found = False
    for path in files:
        if prefixes and not any(x == "" or path == x or path.startswith(x + "/") for x in prefixes):
            continue
        if source is not None:
            data = repo.objects.read(source[path][1])[1]
        elif args.cached:
            data = repo.objects.read(index.entries[path].sha)[1]
        else:
            full = repo.abs_path(path)
            try:
                data = open(full, "rb").read() if not os.path.islink(full) else os.fsencode(os.readlink(full))
            except OSError:
                continue
        lines = data.split(b"\n")
        if lines and lines[-1] == b"":
            lines.pop()
        hits = [(n, line) for n, line in enumerate(lines, 1) if bool(rx.search(line)) != args.invert]
        if not hits:
            continue
        found = True
        shown = quote_path(label + path)
        if args.files_with_matches:
            out(shown)
        elif args.count:
            out(f"{shown}:{len(hits)}")
        elif b"\0" in data:
            out(f"Binary file {shown} matches")
        else:
            for n, line in hits:
                prefix = f"{shown}:" + (f"{n}:" if args.line_number else "")
                out_bytes(prefix.encode() + line + b"\n")
    return 0 if found else 1
