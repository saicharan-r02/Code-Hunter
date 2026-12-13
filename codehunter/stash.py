"""stash: put uncommitted work on a shelf, get a clean tree, bring the work back later.

A stash is made of ordinary commits, laid out exactly like git's so the two tools can read each
other's stashes:

    W  "WIP on main: 1a2b3c4 subject"      tree = tracked files as they are in the work tree
    ├─ parent 1: HEAD when you stashed
    ├─ parent 2: I  "index on main: ..."    tree = what was staged
    └─ parent 3: U  "untracked files on main: ..."    (only with -u)

``refs/stash`` points at the newest W; older stashes live in its reflog (stash@{1}, stash@{2}...).
"""

from __future__ import annotations

import os
import re

from .commands import open_repo, short
from .errors import GitError
from .index import IndexEntry
from .repo import ZERO, Repository
from .util import err, out
from .workflow import _three_way, apply_merge_result

REF = "refs/stash"


# ---------------------------------------------------------------- the stack
def _stack(repo: Repository) -> list[tuple[str, str]]:
    """[(commit, message)], newest first (stash@{0} is element 0)."""
    return [(new, msg) for _old, new, _who, msg in reversed(repo.read_reflog(REF))]


def _pick(repo: Repository, spec: str | None) -> tuple[int, str, str]:
    """'stash@{2}', '2' or None -> (position, commit, message)."""
    stack = _stack(repo)
    if not stack:
        raise GitError("No stash entries found.")
    n = 0
    if spec:
        m = re.fullmatch(r"(?:(?:refs/)?stash@\{(\d+)\}|(\d+))", spec)
        if not m:
            raise GitError(f"'{spec}' is not a stash-like commit")
        n = int(m.group(1) or m.group(2))
    if n >= len(stack):
        raise GitError(f"stash@{{{n}}} is not a valid reference")
    return n, stack[n][0], stack[n][1]


def _write_stack(repo: Repository, rows: list[tuple[str, str, str, str]]) -> None:
    """Replace the reflog of refs/stash (rows are oldest first); keeps each 'old' id consistent."""
    path = os.path.join(repo.git_dir, "logs", REF)
    if not rows:
        repo.delete_ref(REF)
        return
    lines, previous = [], ZERO
    for _old, new, who, msg in rows:
        lines.append(f"{previous} {new} {who}\t{msg}\n")
        previous = new
    with open(path, "w", newline="\n", encoding="utf-8", errors="surrogateescape") as f:
        f.writelines(lines)
    with open(os.path.join(repo.git_dir, REF), "w", newline="\n") as f:
        f.write(rows[-1][1] + "\n")


# ------------------------------------------------------------------ helpers
def _worktree_flat(repo: Repository, index) -> dict[str, tuple[str, str]]:
    """Tracked files as they are on disk now (files deleted from disk are left out)."""
    flat = {}
    for path in index.entries:
        full = repo.abs_path(path)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            continue
        mode, data = repo._read_worktree_blob(full, st)
        flat[path] = (format(mode, "o"), repo.objects.write("blob", data))
    return flat


def _untracked_flat(repo: Repository, index) -> dict[str, tuple[str, str]]:
    flat = {}
    for path in repo.walk_untracked(index, collapse=False):
        full = repo.abs_path(path)
        st = os.lstat(full)
        mode, data = repo._read_worktree_blob(full, st)
        flat[path] = (format(mode, "o"), repo.objects.write("blob", data))
    return flat


def _wip_commit(repo: Repository, tree: str, parents: list[str], message: str) -> str:
    """The stash commit itself. git writes its message WITHOUT a trailing newline; so do we,
    which makes our stash commits byte-identical to git's."""
    head = [f"tree {tree}"] + [f"parent {p}" for p in parents] + \
        [f"author {repo.identity('author')}", f"committer {repo.identity('committer')}"]
    return repo.objects.write("commit", ("\n".join(head) + "\n\n" + message).encode("utf-8", "surrogateescape"))


def _show_status() -> None:
    from .main import build_parser
    ns = build_parser().parse_args(["status"])
    ns.func(ns)


# ----------------------------------------------------------------- commands
def push(repo: Repository, message: str | None, include_untracked: bool, quiet: bool) -> int:
    head = repo.head_sha()
    if not head:
        raise GitError("You do not have the initial commit yet")
    index = repo.load_index()
    if index.conflicts:
        raise GitError("Cannot save the current index state: you have unmerged files")
    head_flat = repo.head_flat()
    worktree = _worktree_flat(repo, index)
    untracked = _untracked_flat(repo, index) if include_untracked else {}
    if worktree == head_flat and index.flat() == head_flat and not untracked:
        out("No local changes to save")
        return 0

    where = f"{repo.current_branch() or '(no branch)'}: {short(head)} {repo.read_commit(head).subject}"
    index_commit = repo.create_commit(repo.write_tree_from_flat(index.flat()), [head], f"index on {where}")
    parents = [head, index_commit]
    if untracked:
        parents.append(repo.create_commit(repo.write_tree_from_flat(untracked), [], f"untracked files on {where}"))
    label = f"On {repo.current_branch() or '(no branch)'}: {message}" if message else f"WIP on {where}"
    stash = _wip_commit(repo, repo.write_tree_from_flat(worktree), parents, label)
    repo.update_ref(REF, stash, label)

    # now make the tree clean again: tracked files back to HEAD (and untracked ones removed for -u)
    repo.apply_tree({**index.flat(), **worktree}, head_flat, index, force=True)
    repo.save_index(index)
    for path in untracked:
        full = repo.abs_path(path)
        if os.path.lexists(full):
            os.unlink(full)
            repo._prune_empty_dirs(path)
    if not quiet:
        out(f"Saved working directory and index state {label}")
    return 0


def apply(repo: Repository, spec: str | None, drop_after: bool, quiet: bool) -> int:
    _n, sha, _msg = _pick(repo, spec)
    stash = repo.read_commit(sha)
    if len(stash.parents) < 2:
        raise GitError(f"{sha} is not a valid stash commit")
    base = repo.flatten_tree(repo.read_commit(stash.parents[0]).tree)
    theirs = repo.flatten_tree(stash.tree)
    head_flat = repo.head_flat()
    index = repo.load_index()
    if index.conflicts:
        raise GitError("Cannot apply a stash in the middle of a merge: you have unmerged files")

    # new (untracked) files must not collide with anything already there
    restored = repo.flatten_tree(repo.read_commit(stash.parents[2]).tree) if len(stash.parents) > 2 else {}
    for path in restored:
        if os.path.lexists(repo.abs_path(path)):
            raise GitError(f"{path} already exists, no checkout\nCould not restore untracked files from stash")

    clean, conflicts = _three_way(repo, base, head_flat, theirs, "Updated upstream", "Stashed changes")
    apply_merge_result(repo, index, head_flat, clean, conflicts, "stash apply")

    # git puts the stashed *changes* back in the work tree, unstaged. Only brand-new files stay staged.
    for path in {p for p in clean if clean[p] != head_flat.get(p)} | {p for p in head_flat if p not in clean and p not in conflicts}:
        if path in head_flat:
            mode, blob = head_flat[path]
            index.entries[path] = IndexEntry(path, blob, int(mode, 8))      # no stat data: "differs from disk"
    repo.save_index(index)
    for path, (mode, blob) in restored.items():
        repo.write_worktree_file(path, mode, blob)

    if conflicts:
        for path in sorted(conflicts):
            out(f"CONFLICT ({conflicts[path].kind}): Merge conflict in {path}")
        err("The stash entry is kept in case you need it again.")
        return 1
    if not quiet:
        _show_status()
    if drop_after:
        drop(repo, spec)
    return 0


def drop(repo: Repository, spec: str | None) -> int:
    n, sha, _msg = _pick(repo, spec)
    rows = repo.read_reflog(REF)
    del rows[len(rows) - 1 - n]
    _write_stack(repo, rows)
    out(f"Dropped refs/stash@{{{n}}} ({sha})")
    return 0


def cmd_stash(args) -> int:
    repo = open_repo()
    action = args.action
    if action == "push":
        return push(repo, args.message, args.include_untracked, args.quiet)
    if action == "list":
        for n, (_sha, msg) in enumerate(_stack(repo)):
            out(f"stash@{{{n}}}: {msg}")
        return 0
    if action in ("apply", "pop"):
        return apply(repo, args.stash, action == "pop", args.quiet)
    if action == "drop":
        return drop(repo, args.stash)
    if action == "clear":
        repo.delete_ref(REF)
        return 0
    if action == "show":
        n, sha, _msg = _pick(repo, args.stash)
        from .main import build_parser
        base = repo.read_commit(sha).parents[0]
        ns = build_parser().parse_args(["diff"] + ([] if args.patch else ["--stat"]) + [base, sha])
        return ns.func(ns)
    raise GitError(f"unknown stash command '{action}'")
