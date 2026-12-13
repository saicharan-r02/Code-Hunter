"""Day-to-day workflow commands: restore, reset, rm, switch, merge and config."""

from __future__ import annotations

import os

from . import config as cfgmod
from .commands import (_check_no_local_changes, _switch_to, open_repo, rel_paths, short,
                       switch_to_target)
from .diff import is_binary, split_lines
from .errors import GitError
from .history import ancestors, merge_bases
from .index import IndexEntry
from .merge3 import merge3
from .repo import Repository
from .util import err, out

ZERO_SHA = "0" * 40


def _says(quiet: bool, text: str) -> None:
    if not quiet:
        err(text)


def _matcher(prefixes: list[str]):
    return lambda p: any(x == "" or p == x or p.startswith(x + "/") for x in prefixes)


# ------------------------------------------------------------------ restore
def restore_paths(repo: Repository, paths: list[str], source: str | None,
                  staged: bool, worktree: bool) -> None:
    """Copy ``paths`` from a source into the index and/or working tree.

    source=None means "the index" for a worktree restore and "HEAD" for a staged one.
    """
    index = repo.load_index()
    prefixes = rel_paths(repo, paths)
    wanted = _matcher(prefixes)
    if source is not None:
        src = repo.flatten_tree(repo.read_commit(repo.resolve_commit(source)).tree)
    elif staged:
        src = repo.head_flat()
    else:
        src = index.flat()

    candidates = {p for p in src if wanted(p)}
    if staged:                                   # paths absent from the source leave the index
        candidates |= {p for p in list(index.entries) + list(index.conflicts) if wanted(p)}
    for raw, prefix in zip(paths, prefixes):
        pool = candidates | {p for p in index.entries if wanted(p) and _matcher([prefix])(p)}
        if not any(_matcher([prefix])(p) for p in pool):
            raise GitError(f"pathspec '{raw}' did not match any file(s) known to git")

    for p in sorted(candidates):
        entry = src.get(p)
        if staged:
            if entry is None:
                index.remove(p)
            else:
                old = index.entries.get(p)
                if old and (old.mode_str, old.sha) == entry:
                    index.conflicts.pop(p, None)
                else:
                    index.add(IndexEntry(p, entry[1], int(entry[0], 8)))
        if worktree:
            if entry is None:
                full = repo.abs_path(p)
                if os.path.lexists(full):
                    os.unlink(full)
                    repo._prune_empty_dirs(p)
            else:
                repo.write_worktree_file(p, entry[0], entry[1])
                cur = index.entries.get(p)
                if cur and cur.sha == entry[1]:          # refresh stat so status stays fast
                    index.entries[p] = IndexEntry.from_stat(
                        p, entry[1], int(entry[0], 8), os.lstat(repo.abs_path(p)))
    repo.save_index(index)


def cmd_restore(args) -> int:
    repo = open_repo()
    if not args.paths:
        raise GitError("you must specify path(s) to restore")
    worktree = args.worktree or not args.staged
    restore_paths(repo, args.paths, args.source, args.staged, worktree)
    return 0


# -------------------------------------------------------------------- reset
def _clear_merge_state(repo: Repository) -> None:
    for name in ("MERGE_HEAD", "MERGE_MSG", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        try:
            os.unlink(os.path.join(repo.git_dir, name))
        except FileNotFoundError:
            pass


def cmd_reset(args) -> int:
    repo = open_repo()
    items = list(args.items)
    commit = None
    if items:
        try:
            repo.resolve_commit(items[0])
            commit = items.pop(0)
        except GitError:
            if not os.path.lexists(items[0]) and not items[0].startswith("-"):
                raise
    mode = "hard" if args.hard else "soft" if args.soft else "mixed"

    if items:                                    # reset [<commit>] -- <paths>
        if args.hard or args.soft:
            raise GitError(f"Cannot do {mode} reset with paths.")
        source = (commit or "HEAD") if repo.head_sha() else None
        restore_paths(repo, items, source, staged=True, worktree=False)
        return 0

    target = repo.resolve_commit(commit or "HEAD")
    new_flat = repo.flatten_tree(repo.read_commit(target).tree)
    index = repo.load_index()
    if mode == "hard":
        old = index.flat()
        head_flat = repo.head_flat()
        for p in index.conflicts:                # make sure conflicted files are cleaned up too
            old.setdefault(p, head_flat.get(p, ("100644", ZERO_SHA)))
        index.conflicts.clear()
        repo.apply_tree(old, new_flat, index, force=True)
    elif mode == "mixed":
        keep = {}
        for p, (m, sha) in new_flat.items():
            cur = index.entries.get(p)
            keep[p] = cur if cur and (cur.mode_str, cur.sha) == (m, sha) else \
                IndexEntry(p, sha, int(m, 8))
        index.entries = keep
        index.conflicts.clear()
    if mode != "soft":
        repo.save_index(index)
        _clear_merge_state(repo)
    repo.set_head_to(target, f"reset: moving to {commit or 'HEAD'}")
    if mode == "hard":
        _says(args.quiet, f"HEAD is now at {short(target)} {repo.read_commit(target).subject}")
    return 0


# ----------------------------------------------------------------------- rm
def cmd_rm(args) -> int:
    repo = open_repo()
    index = repo.load_index()
    head_flat = repo.head_flat()
    doomed: list[str] = []
    problems: list[tuple[str, str]] = []
    for raw, prefix in zip(args.paths, rel_paths(repo, args.paths)):
        hits = sorted(p for p in list(index.entries) + list(index.conflicts)
                      if p == prefix or p.startswith(prefix + "/"))
        if not hits:
            raise GitError(f"pathspec '{raw}' did not match any files")
        if hits != [prefix] and not args.recursive:
            raise GitError(f"not removing '{raw}' recursively without -r")
        doomed += hits
    if not args.force and not args.cached:
        for p in doomed:
            entry = index.entries.get(p)
            if entry is None:                      # an unmerged path: removing it resolves it
                continue
            if repo.file_state(entry, index.mtime_ns) == "modified":
                problems.append((p, "has local modifications"))
            elif head_flat.get(p) != (entry.mode_str, entry.sha):
                problems.append((p, "has changes staged in the index"))
    if problems:
        for p, why in problems:
            err(f"error: the following file {why}:\n    {p}")
        err("(use --cached to keep the file, or -f to force removal)")
        return 1
    for p in doomed:
        index.remove(p)
        if not args.cached:
            full = repo.abs_path(p)
            if os.path.lexists(full):
                os.unlink(full)
                repo._prune_empty_dirs(p)
        _says(args.quiet, f"rm '{p}'")
    repo.save_index(index)
    return 0


# ------------------------------------------------------------------- switch
def cmd_switch(args) -> int:
    repo = open_repo()
    if args.create:
        return switch_to_target(repo, args.target, new_branch=args.create, quiet=args.quiet)
    if not args.target:
        raise GitError("missing branch or commit argument")
    if args.detach:
        sha = repo.resolve_commit(args.target)
        _switch_to(repo, sha, None)
        _says(args.quiet, f"HEAD is now at {short(sha)} {repo.read_commit(sha).subject}")
        return 0
    if not repo.read_ref(f"refs/heads/{args.target}"):
        raise GitError(f"invalid reference: {args.target}")
    return switch_to_target(repo, args.target, quiet=args.quiet)


# -------------------------------------------------------------------- merge
class _Conflict:
    def __init__(self, kind: str, stages: dict[int, tuple[str, str]], content: bytes | None):
        self.kind = kind            # 'content' | 'modify/delete' | 'add/add' | 'mode'
        self.stages = stages        # 1=base 2=ours 3=theirs -> (mode, sha)
        self.content = content      # what to leave in the working tree


def _blob_text(repo: Repository, sha: str | None) -> bytes:
    return repo.objects.read(sha)[1] if sha else b""


def _three_way(repo: Repository, base: dict, ours: dict, theirs: dict,
               our_label: str, their_label: str):
    """Merge three flattened trees. Returns (clean {path: (mode, sha)}, {path: _Conflict})."""
    clean: dict[str, tuple[str, str]] = {}
    conflicts: dict[str, _Conflict] = {}
    for path in sorted(base.keys() | ours.keys() | theirs.keys()):
        b, o, t = base.get(path), ours.get(path), theirs.get(path)
        if o == t:
            pick = o
        elif b == o:
            pick = t
        elif b == t:
            pick = o
        else:
            pick = "conflict"
        if pick != "conflict":
            if pick is not None:
                clean[path] = pick
            continue

        stages = {n: v for n, v in ((1, b), (2, o), (3, t)) if v is not None}
        if o is None or t is None:                       # deleted on one side, edited on the other
            survivor = o or t
            conflicts[path] = _Conflict("modify/delete", stages, _blob_text(repo, survivor[1]))
            continue
        plain = {"100644", "100755"}
        if o[0] not in plain or t[0] not in plain or (b and b[0] not in plain):
            conflicts[path] = _Conflict("content", stages, _blob_text(repo, o[1]))
            continue
        base_data, our_data, their_data = (_blob_text(repo, b[1] if b else None),
                                           _blob_text(repo, o[1]), _blob_text(repo, t[1]))
        if is_binary(our_data) or is_binary(their_data) or is_binary(base_data):
            conflicts[path] = _Conflict("content", stages, our_data)
            continue
        dec = lambda d: split_lines(d.decode("utf-8", "surrogateescape"))
        lines, bad = merge3(dec(base_data), dec(our_data), dec(their_data), our_label, their_label)
        merged = "".join(lines).encode("utf-8", "surrogateescape")
        # Modes: if only one side changed the mode, that side wins.
        if o[0] == t[0] or (b and t[0] == b[0]):
            mode = o[0]
        elif b and o[0] == b[0]:
            mode = t[0]
        else:
            mode, bad = o[0], True
        if bad:
            kind = "add/add" if b is None else "content"
            conflicts[path] = _Conflict(kind, stages, merged)
        else:
            clean[path] = (mode, repo.objects.write("blob", merged))
    return clean, conflicts


def _check_df_conflicts(paths) -> None:
    ordered = sorted(paths)
    taken = set(ordered)
    for p in ordered:
        parts = p.split("/")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) in taken:
                raise GitError(f"directory/file conflict at '{'/'.join(parts[:i])}': "
                               "not supported by this merge implementation")


def _describe(repo: Repository, target: str) -> str:
    if repo.read_ref(f"refs/heads/{target}"):
        return f"branch '{target}'"
    if repo.read_ref(f"refs/tags/{target}"):
        return f"tag '{target}'"
    if repo.read_ref(f"refs/remotes/{target}"):
        return f"remote-tracking branch '{target}'"
    return f"commit '{target}'"


def apply_merge_result(repo: Repository, index, head_flat: dict, clean: dict, conflicts: dict,
                       verb: str) -> None:
    """Write the outcome of ``_three_way`` into the working tree and index.

    Clean paths are checked out; conflicted paths get their markers in the work tree and
    stages 1/2/3 in the index.  Refuses first if that would clobber uncommitted work.
    """
    _check_df_conflicts(set(clean) | set(conflicts))
    touched = {p for p in head_flat.keys() | clean.keys() | conflicts.keys()
               if p in conflicts or head_flat.get(p) != clean.get(p)}
    planned = dict(clean)
    for p in conflicts:
        planned[p] = head_flat.get(p, ("100644", ZERO_SHA))
    _check_no_local_changes(repo, index, head_flat, planned, verb, only=touched)

    repo.apply_tree(head_flat, clean, index)
    for path, c in sorted(conflicts.items()):
        target = repo._safe_target(path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.lexists(target):
            os.unlink(target)
        with open(target, "wb") as f:
            f.write(c.content or b"")
        if any(m == "100755" for m, _ in c.stages.values()):
            os.chmod(target, 0o755)
        index.entries.pop(path, None)
        index.conflicts[path] = {n: IndexEntry(path, sha, int(mode, 8), stage=n)
                                 for n, (mode, sha) in c.stages.items()}
    repo.save_index(index)


def abort_merge(repo: Repository) -> None:
    head_flat = repo.head_flat()
    index = repo.load_index()
    old = index.flat()
    for p in index.conflicts:
        old.setdefault(p, head_flat.get(p, ("100644", ZERO_SHA)))
    index.conflicts.clear()
    repo.apply_tree(old, head_flat, index, force=True)
    repo.save_index(index)
    _clear_merge_state(repo)


def cmd_merge(args) -> int:
    repo = open_repo()
    merge_head_file = os.path.join(repo.git_dir, "MERGE_HEAD")
    if args.abort:
        if not os.path.exists(merge_head_file):
            raise GitError("There is no merge to abort (MERGE_HEAD missing).")
        abort_merge(repo)
        return 0
    if os.path.exists(merge_head_file):
        raise GitError("You have not concluded your merge (MERGE_HEAD exists).\n"
                       "Please, commit your changes before you merge.")
    if not args.target:
        raise GitError("merge: specify a branch or commit to merge")
    head = repo.head_sha()
    if not head:
        raise GitError("cannot merge into a branch with no commits yet")
    theirs = repo.resolve_commit(args.target)
    index = repo.load_index()
    if index.conflicts:
        raise GitError("Merging is not possible because you have unmerged files.")

    if theirs == head or theirs in ancestors(repo, head):
        out("Already up to date.")
        return 0

    head_flat = repo.head_flat()
    their_flat = repo.flatten_tree(repo.read_commit(theirs).tree)

    # Fast-forward: our history is a strict ancestor of theirs.
    if head in ancestors(repo, theirs) and not args.no_ff:
        _check_no_local_changes(repo, index, head_flat, their_flat, "merge")
        out(f"Updating {short(head)}..{short(theirs)}")
        repo.apply_tree(head_flat, their_flat, index)
        repo.save_index(index)
        repo.set_head_to(theirs, f"merge {args.target}: Fast-forward")
        out("Fast-forward")
        return 0

    if index.flat() != head_flat:
        raise GitError("Your local changes would be overwritten by merge.\n"
                       "Please commit or stash them (staged changes block a merge).")
    bases = merge_bases(repo, head, theirs)
    if not bases:
        raise GitError("refusing to merge unrelated histories")
    base_flat = repo.flatten_tree(repo.read_commit(bases[0]).tree)

    label = args.target
    branch = repo.current_branch()
    clean, conflicts = _three_way(repo, base_flat, head_flat, their_flat, "HEAD", label)
    _check_df_conflicts(set(clean) | set(conflicts))

    apply_merge_result(repo, index, head_flat, clean, conflicts, "merge")

    into = f" into {branch}" if branch and branch not in ("main", "master") else ""
    default_msg = f"Merge {_describe(repo, args.target)}{into}"
    message = "\n\n".join(args.message) if args.message else default_msg

    if conflicts:
        with open(merge_head_file, "w", newline="\n") as f:
            f.write(theirs + "\n")
        with open(os.path.join(repo.git_dir, "MERGE_MSG"), "w", newline="\n") as f:
            f.write(message + "\n")
        for path, c in sorted(conflicts.items()):
            if c.kind == "modify/delete":
                gone, kept = ("HEAD", label) if 2 not in c.stages else (label, "HEAD")
                out(f"CONFLICT (modify/delete): {path} deleted in {gone} and modified in {kept}. "
                    f"Version {kept} of {path} left in tree.")
            else:
                out(f"CONFLICT ({c.kind}): Merge conflict in {path}")
        out("Automatic merge failed; fix conflicts and then commit the result.")
        return 1

    tree = repo.write_tree_from_flat(index.flat())
    sha = repo.create_commit(tree, [head, theirs], message)
    repo.set_head_to(sha, f"merge {args.target}: Merge made by the 'three-way' strategy.")
    out("Merge made by the 'three-way' strategy.")
    return 0


# ------------------------------------------------------------------- config
def cmd_config(args) -> int:
    import re as _re
    try:
        repo = open_repo()
    except GitError:
        repo = None
        if not args.use_global:
            raise
    global_path = os.path.expanduser("~/.gitconfig")
    local_path = os.path.join(repo.git_dir, "config") if repo else None

    if args.list_all:
        cfg = cfgmod.Config().load(global_path)
        if repo:
            cfg.load(local_path)
        for k, v in cfg.values.items():
            out(f"{k}={v}")
        return 0
    if not args.key:
        raise GitError("config: a key is required (e.g. user.name)")
    if args.unset:
        path = global_path if args.use_global else local_path
        return 0 if cfgmod.unset_value(path, args.key) else 5
    if args.value is None:
        cfg = cfgmod.Config().load(global_path)
        if repo and not args.use_global:
            cfg.load(local_path)
        value = cfg.get(args.key)
        if value is None:
            return 1
        out(value)
        return 0
    if not _re.fullmatch(r"[A-Za-z0-9.-]+", args.key):
        raise GitError(f"invalid key: {args.key}")
    cfgmod.set_value(global_path if args.use_global else local_path, args.key, args.value)
    return 0
