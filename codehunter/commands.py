"""Command implementations. Each ``cmd_*`` takes parsed args and returns an exit code."""

from __future__ import annotations

import heapq
import os
import sys
from typing import Iterator

from . import diff as diffmod
from .errors import GitError
from .hooks import run_hook
from .index import Index
from .objects import (OBJECT_KINDS, Commit, TreeEntry, format_tree_entry,
                      hash_bytes, parse_commit, parse_tag, parse_tree, split_ident)
from .pretty import parse_pretty, render
from .repo import Repository, check_ref_name, is_dotgit, validate_path
from .util import err, format_date, out, out_bytes, quote_path


def open_repo() -> Repository:
    return Repository.discover(".")


def rel_paths(repo: Repository, paths: list[str]) -> list[str]:
    """Convert command-line paths (relative to cwd) into repo-relative paths."""
    result = []
    for p in paths:
        try:
            rel = os.path.relpath(os.path.abspath(p), repo.work_tree)
        except ValueError:                       # Windows: a different drive can have no relative path
            raise GitError(f"'{p}' is outside repository at '{repo.work_tree}'") from None
        if rel == ".":
            rel = ""
        elif rel == ".." or rel.startswith(".." + os.sep):
            raise GitError(f"'{p}' is outside repository at '{repo.work_tree}'")
        result.append(rel.replace(os.sep, "/"))
    return result


def short(sha: str) -> str:
    return sha[:7]


# =========================================================== plumbing (stages)


def cmd_init(args) -> int:
    path = args.directory or "."
    os.makedirs(path, exist_ok=True)
    repo, created = Repository.init(path, branch=args.initial_branch)
    if os.path.basename(repo.git_dir) == ".git":
        # CODEHUNTER_REPO_DIR=.git is the CodeCrafters mode: this exact line is what the CodeCrafters starter prints.
        out("Initialized git directory" if created else "Reinitialized existing git directory")
    else:
        where = os.path.join(repo.work_tree, os.path.basename(repo.git_dir))
        out(f"Initialized empty hunt repository in {where}" if created else f"Reinitialized existing hunt repository in {where}")
    return 0


def cmd_cat_file(args) -> int:
    repo = open_repo()
    if len(args.objects) == 2:           # git cat-file <type> <object>
        want, name = args.objects
        sha = repo.resolve(name)
        if want in ("commit", "tree") and repo.objects.read(sha)[0] != want:
            sha = repo.peel(sha, want)
        kind, data = repo.objects.read(sha)
        if kind != want:
            raise GitError(f"object {short(sha)} is a {kind}, not a {want}")
        out_bytes(data)
        return 0
    if len(args.objects) != 1:
        raise GitError("cat-file: expected exactly one object name")
    try:
        sha = repo.resolve(args.objects[0])
        kind, data = repo.objects.read(sha)
    except GitError:
        if args.exists:
            return 1
        raise
    if args.exists:
        return 0
    if args.type:
        out(kind)
    elif args.size:
        out(str(len(data)))
    elif args.pretty:
        if kind == "tree":
            for e in parse_tree(data):
                out(format_tree_entry(e))
        else:
            out_bytes(data)   # raw bytes: blobs must not gain a trailing newline
    else:
        raise GitError("cat-file: one of -p, -t, -s, -e or '<type> <object>' is required")
    return 0


def cmd_hash_object(args) -> int:
    if args.kind not in OBJECT_KINDS:
        raise GitError(f"invalid object type '{args.kind}'")
    repo = open_repo() if args.write else None
    sources = []
    if args.stdin:
        sources.append(sys.stdin.buffer.read())
    for path in args.files:
        with open(path, "rb") as f:
            sources.append(f.read())
    if not sources:
        raise GitError("hash-object: no input (give a file or --stdin)")
    for data in sources:
        sha = repo.objects.write(args.kind, data) if repo else hash_bytes(args.kind, data)
        out(sha)
    return 0


def cmd_ls_tree(args) -> int:
    repo = open_repo()
    tree = repo.resolve_tree(args.tree)

    def walk(sha: str, prefix: str) -> None:
        for e in repo.read_tree(sha):
            path = prefix + e.name
            if args.recursive and e.is_tree:
                walk(e.sha, path + "/")
            elif args.name_only:
                out(quote_path(path))
            else:
                out(format_tree_entry(TreeEntry(e.mode, quote_path(path), e.sha)))

    walk(tree, "")
    return 0


def cmd_write_tree(args) -> int:
    repo = open_repo()
    index = repo.load_index()
    if index.entries and not args.worktree:
        out(repo.write_tree_from_flat(index.flat()))
    else:
        # No staging area yet (e.g. the CodeCrafters tests): snapshot the directory.
        out(repo.write_tree_from_directory())
    return 0


def cmd_commit_tree(args) -> int:
    repo = open_repo()
    tree = repo.resolve_tree(args.tree)
    parents = [repo.resolve_commit(p) for p in (args.parent or [])]
    if args.message:
        message = "\n\n".join(args.message)
    else:
        message = sys.stdin.read()
    out(repo.create_commit(tree, parents, message))
    return 0


# ================================================================= porcelain


def _collect_files(repo: Repository, index: Index, rel_dir: str,
                   tracked_dirs: set[str]) -> Iterator[str]:
    """Files under rel_dir that `add` should consider (ignored files are skipped
    unless already tracked)."""
    base = repo.abs_path(rel_dir) if rel_dir else repo.work_tree
    for e in sorted(os.scandir(base), key=lambda e: e.name):
        if is_dotgit(e.name):
            continue
        rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
        if e.is_dir(follow_symlinks=False):
            if repo.ignore.is_ignored(rel, True) and rel not in tracked_dirs:
                continue
            yield from _collect_files(repo, index, rel, tracked_dirs)
        elif rel in index.entries or not repo.ignore.is_ignored(rel, False):
            yield rel


def _stage_file(repo: Repository, index: Index, rel: str) -> None:
    existing = index.entries.get(rel)
    if existing and repo.file_state(existing, index.mtime_ns) == "ok":
        return
    index.add(repo.entry_for_file(rel))


def cmd_add(args) -> int:
    repo = open_repo()
    index = repo.load_index()
    targets = args.paths or (["."] if args.all else [])
    if not targets:
        raise GitError("Nothing specified, nothing added.")
    tracked_dirs = index.tracked_dirs()
    for rel in rel_paths(repo, targets):
        if any(is_dotgit(part) for part in rel.split("/")):
            continue
        full = repo.abs_path(rel) if rel else repo.work_tree
        if os.path.lexists(full):
            if os.path.isdir(full) and not os.path.islink(full):
                for f in _collect_files(repo, index, rel, tracked_dirs):
                    _stage_file(repo, index, f)
                prefix = rel + "/" if rel else ""      # stage deletions inside it too
                for p, e in list(index.entries.items()):
                    if p.startswith(prefix) and repo.file_state(e) == "deleted":
                        index.remove(p)
            else:
                if rel not in index.entries and repo.ignore.is_ignored(rel, False):
                    err(f"The following paths are ignored by one of your .gitignore files:\n{rel}")
                    continue
                _stage_file(repo, index, rel)
        else:
            gone = [p for p in list(index.entries) + list(index.conflicts)
                    if p == rel or p.startswith(rel + "/")]
            if not gone:
                raise GitError(f"pathspec '{rel}' did not match any files")
            for p in gone:
                index.remove(p)
    repo.save_index(index)
    return 0


def _change_rows(repo: Repository, old: dict, new: dict) -> list[tuple[str, int, int, bool]]:
    """(path, inserted, deleted, binary) for every path that differs between two flat trees."""
    old_v, new_v = _tree_versions(repo, old), _tree_versions(repo, new)
    rows = []
    for path in sorted(old_v.keys() | new_v.keys()):
        a, b = old_v.get(path), new_v.get(path)
        if a and b and a.sha == b.sha and a.mode == b.mode:
            continue
        ins, dels, binary = diffmod.count_changes(a, b)
        rows.append((path, ins, dels, binary))
    return rows


def cmd_commit(args) -> int:
    repo = open_repo()
    index = repo.load_index()
    if index.conflicts:
        err("error: Committing is not possible because you have unmerged files.\n"
            "hint: Fix them up in the work tree, and then use 'git add/rm <file>'\n"
            "hint: as appropriate to mark resolution and make a commit.")
        for p in sorted(index.conflicts):
            err(f"U\t{p}")
        raise GitError("Exiting because of an unresolved conflict.")
    if args.all:                             # -a: stage modifications and deletions
        for p, e in list(index.entries.items()):
            state = repo.file_state(e, index.mtime_ns)
            if state == "deleted":
                index.remove(p)
            elif state == "modified":
                index.add(repo.entry_for_file(p))
        repo.save_index(index)

    merge_head_file = os.path.join(repo.git_dir, "MERGE_HEAD")
    merging = os.path.exists(merge_head_file)
    pick_file = os.path.join(repo.git_dir, "CHERRY_PICK_HEAD")
    mid_pick = os.path.exists(pick_file)
    mid_replay = mid_pick or os.path.exists(os.path.join(repo.git_dir, "REVERT_HEAD"))
    head = repo.head_sha()
    if args.amend and not head:
        raise GitError("You have nothing to amend.")
    if args.amend and merging:
        raise GitError("You are in the middle of a merge -- cannot amend.")

    if args.message:
        message = "\n\n".join(args.message)
    elif args.file:
        with (sys.stdin if args.file == "-" else open(args.file, encoding="utf-8")) as f:
            message = f.read()
    elif (merging or mid_replay) and os.path.exists(os.path.join(repo.git_dir, "MERGE_MSG")):
        with open(os.path.join(repo.git_dir, "MERGE_MSG"), encoding="utf-8") as f:
            message = f.read()
    elif args.amend:
        message = repo.read_commit(head).message
    else:
        raise GitError("Aborting commit due to empty commit message (use -m or -F).")
    message = message.strip()
    if not message:
        raise GitError("Aborting commit due to empty commit message.")

    parent_flat = repo.head_flat()
    flat = index.flat()
    if args.amend:
        parents = repo.read_commit(head).parents
        base_flat = (repo.flatten_tree(repo.read_commit(parents[0]).tree) if parents else {})
    else:
        parents = [head] if head else []
        base_flat = parent_flat
        if merging:
            parents.append(repo.resolve_commit(open(merge_head_file).read().strip()))
        elif not args.allow_empty and ((head and flat == parent_flat) or (not head and not flat)):
            out("nothing to commit, working tree clean")
            return 1

    if not getattr(args, "no_guard", False) and not merging:
        from .guard import check_before_commit          # lazy: guard imports this module
        check_before_commit(repo, base_flat)
    tree = repo.write_tree_from_flat(flat)
    author = None
    if mid_pick:                              # a cherry-pick keeps the original author
        with open(pick_file) as f:
            author = repo.read_commit(f.read().strip()).author
    sha = repo.create_commit(tree, parents, message, author)
    kind = ("amend" if args.amend else "merge" if merging else "cherry-pick" if mid_replay
            else "initial" if not parents else "")
    repo.set_head_to(sha, f"commit{f' ({kind})' if kind else ''}: {message.split(chr(10), 1)[0]}")
    for name in ("MERGE_HEAD", "MERGE_MSG", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        try:
            os.unlink(os.path.join(repo.git_dir, name))
        except FileNotFoundError:
            pass
    if os.path.basename(repo.git_dir) != ".git" and not mid_pick and repo.identity_is_default():
        err("note: this commit says it is by 'CodeHunter User <codehunter@example.com>'. Put your own name on it once:\n"
            '      hunt config --global user.name "Your Name"\n'
            '      hunt config --global user.email "you@example.com"')
    if args.quiet:
        run_hook(repo, "post-commit")
        return 0

    branch = repo.current_branch() or "detached HEAD"
    root = " (root-commit)" if not parents else ""
    subject = message.split("\n", 1)[0]
    out(f"[{branch}{root} {short(sha)}] {subject}")
    rows = _change_rows(repo, base_flat, flat)
    if rows:
        out(diffmod.summary_line(rows))
    for path in sorted(flat.keys() - base_flat.keys()):
        out(f" create mode {flat[path][0]} {path}")
    for path in sorted(base_flat.keys() - flat.keys()):
        out(f" delete mode {base_flat[path][0]} {path}")
    if not getattr(args, "no_review", False) and not merging:
        from . import quickcheck                        # lazy: keeps `commit` quick when there is nothing to check
        if quickcheck.enabled(repo):
            for line in quickcheck.commit_lines(repo, base_flat, flat):
                out(line)
    run_hook(repo, "post-commit")
    return 0


_UNMERGED = {frozenset({1, 2, 3}): "UU", frozenset({2, 3}): "AA", frozenset({1, 3}): "DU",
             frozenset({1, 2}): "UD", frozenset({2}): "AU", frozenset({3}): "UA"}
_UNMERGED_LABEL = {"UU": "both modified:", "AA": "both added:", "DU": "deleted by us:",
                   "UD": "deleted by them:", "AU": "added by us:", "UA": "added by them:"}


def _status(repo: Repository):
    index = repo.load_index()
    head_flat, idx_flat = repo.head_flat(), index.flat()
    unmerged = {p: _UNMERGED.get(frozenset(st), "UU") for p, st in index.conflicts.items()}
    staged = {}
    for p in head_flat.keys() | idx_flat.keys():
        if p in unmerged:
            continue
        if p not in head_flat:
            staged[p] = "A"
        elif p not in idx_flat:
            staged[p] = "D"
        elif head_flat[p] != idx_flat[p]:
            staged[p] = "M"
    unstaged = {}
    for p, e in index.entries.items():
        state = repo.file_state(e, index.mtime_ns)
        if state == "deleted":
            unstaged[p] = "D"
        elif state == "modified":
            unstaged[p] = "M"
    untracked = list(repo.walk_untracked(index))
    return staged, unstaged, untracked, unmerged


def _upstream(repo: Repository, branch: str | None):
    """(display name, ahead, behind) for the branch's upstream, if one is configured."""
    from .history import ahead_behind
    if not branch:
        return None
    remote = repo.config.get(f"branch.{branch}.remote")
    merge = repo.config.get(f"branch.{branch}.merge")
    if not remote or not merge:
        return None
    name = f"{remote}/{merge[len('refs/heads/'):]}"
    local, theirs = repo.head_sha(), repo.read_ref(f"refs/remotes/{name}")
    if not local or not theirs:
        return None
    ahead, behind = ahead_behind(repo, local, theirs)
    return name, ahead, behind


def cmd_status(args) -> int:
    repo = open_repo()
    staged, unstaged, untracked, unmerged = _status(repo)

    if args.short:
        for p in sorted(staged.keys() | unstaged.keys() | unmerged.keys()):
            code = unmerged.get(p) or f"{staged.get(p, ' ')}{unstaged.get(p, ' ')}"
            out(f"{code} {quote_path(p)}")
        for p in untracked:
            out(f"?? {quote_path(p)}")
        return 0

    branch, head = repo.current_branch(), repo.head_sha()
    if branch:
        out(f"On branch {branch}")
    else:
        out(f"HEAD detached at {short(head)}" if head else "HEAD detached")
    up = _upstream(repo, branch)
    if up:
        name, ahead, behind = up
        plural = lambda n: f"{n} commit{'s' if n != 1 else ''}"
        if ahead and behind:
            out(f"Your branch and '{name}' have diverged,\n"
                f"and have {ahead} and {behind} different commits each, respectively.")
        elif ahead:
            out(f"Your branch is ahead of '{name}' by {plural(ahead)}.")
        elif behind:
            out(f"Your branch is behind '{name}' by {plural(behind)}, and can be fast-forwarded.")
        else:
            out(f"Your branch is up to date with '{name}'.")
    if not head:
        out("\nNo commits yet")
    if os.path.exists(os.path.join(repo.git_dir, "MERGE_HEAD")):
        if unmerged:
            out("\nYou have unmerged paths.\n  (fix conflicts and run \"git commit\")\n"
                "  (use \"git merge --abort\" to abort the merge)")
        else:
            out("\nAll conflicts fixed but you are still merging.\n"
                "  (use \"git commit\" to conclude merge)")
    labels = {"A": "new file:   ", "M": "modified:   ", "D": "deleted:    "}
    if staged:
        out("\nChanges to be committed:")
        out('  (use "git restore --staged <file>..." to unstage)' if head else
            '  (use "git rm --cached <file>..." to unstage)')
        for p in sorted(staged):
            out(f"\t{labels[staged[p]]}{quote_path(p)}")
    if unmerged:
        out("\nUnmerged paths:\n  (use \"git add <file>...\" to mark resolution)")
        for p in sorted(unmerged):
            out(f"\t{_UNMERGED_LABEL[unmerged[p]]:<17}{quote_path(p)}")
    if unstaged:
        out("\nChanges not staged for commit:")
        out('  (use "git add <file>..." to update what will be committed)')
        out('  (use "git restore <file>..." to discard changes in working directory)')
        for p in sorted(unstaged):
            out(f"\t{labels[unstaged[p]]}{quote_path(p)}")
    if untracked:
        out("\nUntracked files:")
        out('  (use "git add <file>..." to include in what will be committed)')
        for p in untracked:
            out(f"\t{quote_path(p)}")
    out()
    if not staged and not unstaged and not untracked and not unmerged:
        out("nothing to commit, working tree clean" if head else
            "nothing to commit (create/copy files and use \"git add\" to track)")
    elif not staged and (unstaged or unmerged):
        out('no changes added to commit (use "git add" and/or "git commit -a")')
    elif not staged and untracked:
        out('nothing added to commit but untracked files present (use "git add" to track)')
    if (staged or unstaged or untracked) and not unmerged:
        from . import quickcheck
        if quickcheck.enabled(repo):
            paths = [p for p, s in {**staged, **unstaged}.items() if s != "D"] + [p for p in untracked if not p.endswith("/")]
            lines = quickcheck.status_lines(repo, paths)
            if lines:
                out()
                for line in lines:
                    out(line)
    return 0


def _walk_history(repo: Repository, starts: list[str] | str) -> Iterator[tuple[str, Commit]]:
    """Commits reachable from ``starts``, newest committer date first."""
    if isinstance(starts, str):
        starts = [starts]
    heap, seen, counter = [], set(), 0

    def push(sha: str) -> None:
        nonlocal counter
        if sha in seen:
            return
        seen.add(sha)
        commit = repo.read_commit(sha)
        ts = split_ident(commit.committer)[2]
        heapq.heappush(heap, (-ts, counter, sha, commit))
        counter += 1

    for start in starts:
        push(start)
    while heap:
        _, _, sha, commit = heapq.heappop(heap)
        yield sha, commit
        for parent in commit.parents:
            push(parent)


def _decorations(repo: Repository) -> dict[str, list[str]]:
    """sha -> ref names pointing at it, formatted like git's '(HEAD -> main, tag: v1)'."""
    deco: dict[str, list[str]] = {}
    head_branch = repo.head_ref()
    for ref, sha in sorted(repo.list_refs("refs/").items()):
        if ref.startswith("refs/tags/"):
            label = "tag: " + ref[len("refs/tags/"):]
            # an annotated tag decorates the commit it points to
            try:
                sha = repo.peel(sha, "commit")
            except GitError:
                continue
        elif ref.startswith("refs/heads/"):
            label = ref[len("refs/heads/"):]
            if ref == head_branch:
                label = "HEAD -> " + label
        elif ref.startswith("refs/remotes/"):
            label = ref[len("refs/remotes/"):]
        else:
            continue
        deco.setdefault(sha, []).append(label)
    head = repo.head_sha()
    if head and head_branch is None:
        deco.setdefault(head, []).insert(0, "HEAD")
    for names in deco.values():                    # git lists 'HEAD ->' first
        names.sort(key=lambda n: not n.startswith("HEAD"))
    return deco


def _print_commit(sha: str, commit: Commit, oneline: bool = False,
                  deco: dict[str, list[str]] | None = None) -> None:
    names = (deco or {}).get(sha)
    tag = f" ({', '.join(names)})" if names else ""
    if oneline:
        out(f"{short(sha)}{tag} {commit.subject}")
        return
    name, email, ts, tz = split_ident(commit.author)
    out(f"commit {sha}{tag}")
    if len(commit.parents) > 1:
        out("Merge: " + " ".join(short(p) for p in commit.parents))
    out(f"Author: {name} <{email}>")
    out(f"Date:   {format_date(ts, tz)}")
    out()
    for line in commit.message.strip("\n").split("\n"):
        out("    " + line)


def _log_filter(args):
    """A predicate for `log --author/--grep/--since/--until/--merges/--no-merges`, or None if none was given."""
    import re
    flags = re.IGNORECASE if args.regexp_ignore_case else 0
    try:
        authors = [re.compile(a, flags) for a in args.author or []]
        greps = [re.compile(g, flags) for g in args.grep or []]
    except re.error as e:
        raise GitError(f"invalid regular expression: {e}") from None
    since = until = None
    if args.since or args.until:
        from .toolkit import parse_since             # lazy: toolkit imports this module
        since = parse_since(args.since) if args.since else None
        until = parse_since(args.until) if args.until else None
    if not (authors or greps or since is not None or until is not None or args.merges or args.no_merges):
        return None

    def keep(commit) -> bool:
        if args.merges and len(commit.parents) < 2:
            return False
        if args.no_merges and len(commit.parents) > 1:
            return False
        when = split_ident(commit.committer)[2]
        if (since is not None and when < since) or (until is not None and when > until):
            return False
        if authors:
            name, email = split_ident(commit.author)[:2]
            if not any(a.search(f"{name} <{email}>") for a in authors):
                return False
        return not greps or any(g.search(commit.message) for g in greps)

    return keep


def cmd_log(args) -> int:
    repo = open_repo()
    if args.all:
        starts = []
        for sha in repo.list_refs("refs/").values():
            try:
                starts.append(repo.peel(sha, "commit"))   # tags may point at non-commits
            except GitError:
                pass
        if repo.head_sha():
            starts.append(repo.head_sha())
        if not starts:
            raise GitError("this repository does not have any commits yet")
    else:
        if not repo.head_sha() and not args.rev:
            raise GitError(f"your current branch '{repo.current_branch() or 'HEAD'}' "
                           "does not have any commits yet")
        starts = [repo.resolve_commit(args.rev or "HEAD")]
    template = parse_pretty(args.format) if args.format else None
    needs_refs = template is not None and ("%d" in template or "%D" in template)
    deco = _decorations(repo) if (sys.stdout.isatty() or args.decorate or needs_refs) else None
    keep = _log_filter(args)
    reviews = {}
    if getattr(args, "reviews", False):
        from .reviewlog import reviews_by_commit
        reviews = reviews_by_commit(repo)
    first = True
    shown = 0
    for sha, commit in _walk_history(repo, starts):
        if keep and not keep(commit):
            continue
        if args.max_count is not None and shown >= args.max_count:
            break
        shown += 1
        if template is not None:                      # one custom line per commit, like git
            out(render(template, sha, commit, deco))
            if sha in reviews:
                out(f"CodeHunter: {reviews[sha]}")
            continue
        if not first and not args.oneline:
            out()
        first = False
        _print_commit(sha, commit, args.oneline, deco)
        if sha in reviews:
            out(f"    CodeHunter: {reviews[sha]}")
    return 0


def _blob_version(repo: Repository, mode: str, sha: str) -> diffmod.Version:
    return diffmod.Version(mode, sha, lambda: repo.objects.read(sha)[1])


def _tree_versions(repo: Repository, flat: dict) -> dict[str, diffmod.Version]:
    return {p: _blob_version(repo, m, s) for p, (m, s) in flat.items()}


def _worktree_versions(repo: Repository, index: Index) -> dict[str, diffmod.Version]:
    """Index entries as they currently exist on disk (missing files are omitted)."""
    versions = {}
    for p, e in index.entries.items():
        full = repo.abs_path(p)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            continue
        mode, data = repo._read_worktree_blob(full, st)
        versions[p] = diffmod.Version(format(mode, "o"), hash_bytes("blob", data),
                                      lambda d=data: d)
    return versions


def cmd_diff(args) -> int:
    repo = open_repo()
    revs, paths = [], []
    for a in args.args:
        try:
            revs.append(repo.resolve_commit(a))
        except GitError:
            paths.append(a)
    prefixes = rel_paths(repo, paths) if paths else []

    def wanted(p: str) -> bool:
        return not prefixes or any(x == "" or p == x or p.startswith(x + "/") for x in prefixes)

    index = repo.load_index()
    if len(revs) == 2:
        old = repo.flatten_tree(repo.read_commit(revs[0]).tree)
        new = repo.flatten_tree(repo.read_commit(revs[1]).tree)
        old_v, new_v = _tree_versions(repo, old), _tree_versions(repo, new)
    elif args.cached:
        base = repo.flatten_tree(repo.read_commit(revs[0]).tree) if revs else repo.head_flat()
        old_v, new_v = _tree_versions(repo, base), _tree_versions(repo, index.flat())
    elif len(revs) == 1:
        old_v = _tree_versions(repo, repo.flatten_tree(repo.read_commit(revs[0]).tree))
        new_v = _worktree_versions(repo, index)
    else:
        old_v, new_v = _tree_versions(repo, index.flat()), _worktree_versions(repo, index)
        # A tracked file missing from disk shows as deleted; _worktree_versions omits it.

    old_v = {p: v for p, v in old_v.items() if wanted(p)}
    new_v = {p: v for p, v in new_v.items() if wanted(p)}
    changed = [p for p in sorted(old_v.keys() | new_v.keys())
               if not (old_v.get(p) and new_v.get(p)
                       and old_v[p].sha == new_v[p].sha and old_v[p].mode == new_v[p].mode)]
    if args.name_only:
        for p in changed:
            out(quote_path(p))
    elif args.name_status:
        for p in changed:
            out(f"{'A' if p not in old_v else 'D' if p not in new_v else 'M'}\t{quote_path(p)}")
    elif args.stat:
        rows = [(p, *diffmod.count_changes(old_v.get(p), new_v.get(p))) for p in changed]
        for line in diffmod.stat_lines(rows):
            out(line)
    else:
        for chunk in diffmod.diff_maps(old_v, new_v):
            out(chunk, end="")
    return 1 if (args.exit_code and changed) else 0


def cmd_show(args) -> int:
    repo = open_repo()
    sha = repo.resolve(args.object or "HEAD")
    kind, data = repo.objects.read(sha)
    if kind == "commit":
        commit = parse_commit(data)
        _print_commit(sha, commit)
        new = repo.flatten_tree(commit.tree)
        old = repo.flatten_tree(repo.read_commit(commit.parents[0]).tree) if commit.parents else {}
        if len(commit.parents) <= 1:
            chunks = list(diffmod.diff_maps(_tree_versions(repo, old), _tree_versions(repo, new)))
            if chunks:
                out()
                for c in chunks:
                    out(c, end="")
        from .reviewlog import review_of
        note = review_of(repo, sha)
        if note:
            out(f"\nCodeHunter review: {note}")
    elif kind == "tree":
        out(f"tree {args.object or 'HEAD'}\n")
        for e in parse_tree(data):
            out(e.name + ("/" if e.is_tree else ""))
    elif kind == "tag":
        out_bytes(data)
    else:
        out_bytes(data)
    return 0


def cmd_branch(args) -> int:
    from .history import is_ancestor
    repo = open_repo()
    current = repo.current_branch()

    if args.delete or args.force_delete:
        for name in args.names:
            sha = repo.read_ref(f"refs/heads/{name}")
            if not sha:
                raise GitError(f"branch '{name}' not found.")
            if name == current:
                raise GitError(f"cannot delete branch '{name}' checked out in '{repo.work_tree}'")
            head = repo.head_sha()
            if not args.force_delete and head and not is_ancestor(repo, sha, head):
                raise GitError(f"the branch '{name}' is not fully merged.\n"
                               f"If you are sure you want to delete it, run 'git branch -D {name}'.")
            repo.delete_ref(f"refs/heads/{name}")
            out(f"Deleted branch {name} (was {short(sha)}).")
        return 0

    if args.move:                                   # -m [old] new
        old, new = (current, args.names[0]) if len(args.names) == 1 else tuple(args.names[:2])
        if not old or not new or len(args.names) not in (1, 2):
            raise GitError("branch -m: expected [<old-name>] <new-name>")
        sha = repo.read_ref(f"refs/heads/{old}")
        check_ref_name(f"refs/heads/{new}")
        if sha is None and old != current:
            raise GitError(f"no branch named '{old}'")
        if repo.read_ref(f"refs/heads/{new}"):
            raise GitError(f"a branch named '{new}' already exists")
        if sha:
            history = repo.read_reflog(f"refs/heads/{old}")
            repo.delete_ref(f"refs/heads/{old}")
            for o, n, _who, m in history:                    # the log follows the branch
                repo.append_reflog(f"refs/heads/{new}", o, n, m)
            repo.update_ref(f"refs/heads/{new}", sha, f"Branch: renamed refs/heads/{old} to refs/heads/{new}")
        if old == current:
            repo.write_symbolic_ref("HEAD", f"refs/heads/{new}")
        return 0

    if args.names:                                  # create
        name = args.names[0]
        check_ref_name(f"refs/heads/{name}")
        if repo.read_ref(f"refs/heads/{name}"):
            raise GitError(f"a branch named '{name}' already exists")
        start = repo.resolve_commit(args.names[1] if len(args.names) > 1 else "HEAD")
        repo.update_ref(f"refs/heads/{name}", start)
        return 0

    rows: list[tuple[str, str, str | None]] = []   # (label, marker, sha)
    if not args.remotes or args.all:
        names = sorted(n[len("refs/heads/"):] for n in repo.list_refs("refs/heads/"))
        if current and current not in names:
            names.append(current)                  # unborn branch still shows up as current
            names.sort()
        rows += [(n, "* " if n == current else "  ", repo.read_ref(f"refs/heads/{n}"))
                 for n in names]
    if args.remotes or args.all:
        for ref, sha in sorted(repo.list_refs("refs/remotes/").items()):
            label = ref[len("refs/"):] if args.all else ref[len("refs/remotes/"):]
            if not label.endswith("/HEAD"):
                rows.append((label, "  ", sha))
    if current is None and repo.head_sha():
        out(f"* (HEAD detached at {short(repo.head_sha())})")
    width = max((len(r[0]) for r in rows), default=0)
    for label, marker, sha in rows:
        if args.verbose and sha:
            out(f"{marker}{label.ljust(width)} {short(sha)} {repo.read_commit(sha).subject}")
        else:
            out(marker + label)
    return 0


def _check_no_local_changes(repo: Repository, index: Index, old: dict, new: dict,
                            verb: str, only: set | None = None) -> None:
    """Abort if moving from ``old`` to ``new`` would overwrite uncommitted work.

    Paths identical in both trees are left alone (their local edits simply carry
    over); only paths that actually change are checked - exactly git's rule.
    """
    paths = only if only is not None else \
        {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
    for path in paths:                       # hostile tree? say so before anything else
        if path in new:
            validate_path(path)
    conflicts = []
    for path in paths:
        entry = index.entries.get(path)
        if entry is not None:
            dirty = (repo.file_state(entry, index.mtime_ns) != "ok"
                     or old.get(path) != (entry.mode_str, entry.sha))
            if dirty:
                conflicts.append(path)
        elif path in new and os.path.lexists(repo.abs_path(path)):
            conflicts.append(path)                    # an untracked file is in the way
    if conflicts:
        listing = "\n".join("\t" + p for p in sorted(conflicts))
        advice = ("switch branches" if verb == "checkout" else verb)
        raise GitError(f"Your local changes to the following files would be overwritten "
                       f"by {verb}:\n{listing}\nPlease commit your changes or stash them "
                       f"before you {advice}.")


def _switch_to(repo: Repository, sha: str, branch: str | None, log: bool = True) -> None:
    old_head = repo.head_sha()
    from_name = repo.current_branch() or short(old_head or sha)
    index = repo.load_index()
    old = repo.head_flat()
    new = repo.flatten_tree(repo.read_commit(sha).tree)
    _check_no_local_changes(repo, index, old, new, "checkout")
    repo.apply_tree(old, new, index)
    repo.save_index(index)
    if branch:
        repo.write_symbolic_ref("HEAD", f"refs/heads/{branch}")
    else:
        with open(os.path.join(repo.git_dir, "HEAD"), "w", newline="\n") as f:
            f.write(sha + "\n")
    if log:
        repo.log_head_move(old_head, sha, f"checkout: moving from {from_name} to {branch or short(sha)}")


def switch_to_target(repo: Repository, target: str | None, new_branch: str | None = None,
                     quiet: bool = False) -> int:
    """Shared by ``checkout`` and ``switch``: move HEAD to a branch or commit."""
    say = (lambda _t: None) if quiet else err
    if new_branch:
        check_ref_name(f"refs/heads/{new_branch}")
        if repo.read_ref(f"refs/heads/{new_branch}"):
            raise GitError(f"a branch named '{new_branch}' already exists")
        if not repo.head_sha() and not target:        # unborn: only HEAD moves
            repo.write_symbolic_ref("HEAD", f"refs/heads/{new_branch}")
            say(f"Switched to a new branch '{new_branch}'")
            return 0
        sha = repo.resolve_commit(target or "HEAD")
        old_head, from_name = repo.head_sha(), repo.current_branch() or short(repo.head_sha() or sha)
        _switch_to(repo, sha, None, log=False)
        repo.update_ref(f"refs/heads/{new_branch}", sha, f"branch: Created from {target or 'HEAD'}")
        repo.write_symbolic_ref("HEAD", f"refs/heads/{new_branch}")
        repo.log_head_move(old_head, sha, f"checkout: moving from {from_name} to {new_branch}")
        say(f"Switched to a new branch '{new_branch}'")
        return 0

    if not target:
        raise GitError("checkout: a branch or commit is required")
    sha = repo.read_ref(f"refs/heads/{target}")
    if sha:
        if repo.current_branch() == target:
            say(f"Already on '{target}'")
            return 0
        _switch_to(repo, sha, target)
        say(f"Switched to branch '{target}'")
    else:
        sha = repo.resolve_commit(target)
        _switch_to(repo, sha, None)
        say(f"HEAD is now at {short(sha)} {repo.read_commit(sha).subject}")
    return 0


def cmd_checkout(args) -> int:
    from .workflow import restore_paths
    repo = open_repo()
    if args.new_branch:
        return switch_to_target(repo, args.target, args.new_branch, args.quiet)
    paths = list(args.paths or [])
    target = args.target
    if target and not paths:
        # `checkout <name>`: a branch or commit if it resolves to one, else a file to restore.
        try:
            repo.resolve_commit(target)
        except GitError:
            if os.path.lexists(target) or any(p == target or p.startswith(target + "/")
                                              for p in repo.load_index().entries):
                paths, target = [target], None
            else:
                raise
    if paths:
        restore_paths(repo, paths, target, staged=bool(target), worktree=True)
        return 0
    return switch_to_target(repo, target, None, args.quiet)


def cmd_tag(args) -> int:
    repo = open_repo()
    if args.delete:
        for name in args.names:
            if not repo.read_ref(f"refs/tags/{name}"):
                raise GitError(f"tag '{name}' not found.")
            repo.delete_ref(f"refs/tags/{name}")
            out(f"Deleted tag '{name}'")
        return 0
    if not args.names:
        for name in sorted(n[len("refs/tags/"):] for n in repo.list_refs("refs/tags/")):
            out(name)
        return 0
    name = args.names[0]
    check_ref_name(f"refs/tags/{name}")
    if repo.read_ref(f"refs/tags/{name}") and not args.force:
        raise GitError(f"tag '{name}' already exists")
    target = repo.resolve(args.names[1] if len(args.names) > 1 else "HEAD")
    if args.message:
        kind = repo.objects.read(target)[0]
        body = (f"object {target}\ntype {kind}\ntag {name}\ntagger {repo.identity('committer')}\n\n"
                + "\n\n".join(args.message) + "\n")
        target = repo.objects.write("tag", body.encode("utf-8", "surrogateescape"))
    repo.update_ref(f"refs/tags/{name}", target)
    return 0


def cmd_ls_files(args) -> int:
    repo = open_repo()
    index = repo.load_index()
    if args.others:
        for p in repo.walk_untracked(index, collapse=False):
            out(quote_path(p))
        return 0
    for p in sorted(index.entries, key=os.fsencode):
        e = index.entries[p]
        out(f"{e.mode_str} {e.sha} {e.stage}\t{quote_path(p)}" if args.stage else quote_path(p))
    return 0


def _abbrev_ref(repo: Repository, name: str) -> str:
    """The short, human name of a ref: HEAD -> main, refs/tags/v1 -> v1."""
    if name in ("HEAD", "@"):
        return repo.current_branch() or "HEAD"
    for prefix in ("refs/heads/", "refs/tags/", "refs/remotes/"):
        if name.startswith(prefix):
            return name[len(prefix):]
        if repo.read_ref(prefix + name):
            return name
    return name


def cmd_rev_parse(args) -> int:
    repo = open_repo()
    if not (args.revs or args.git_dir or args.show_toplevel or args.is_inside_work_tree):
        raise GitError("usage: hunt rev-parse [--git-dir | --show-toplevel | --abbrev-ref | --short] <rev>...")
    if args.git_dir:
        out(os.path.relpath(repo.git_dir))
    if args.show_toplevel:
        out(repo.work_tree)
    if args.is_inside_work_tree:
        out("true")
    for item in args.revs:
        if args.abbrev_ref:
            repo.resolve(item)                       # still an error if it names nothing
            out(_abbrev_ref(repo, item))
        else:
            sha = repo.resolve(item)
            out(sha[:7] if args.short else sha)
    return 0


def fsck(repo: Repository) -> tuple[list[str], list[str], int]:
    """Check every object and ref. Returns (error messages, 'dangling ...' lines, objects checked)."""
    store = repo.objects
    errors: list[str] = []
    referenced: set[str] = set()
    kinds: dict[str, str] = {}
    shas = list(store.iter_shas())

    def need(owner: str, target: str, what: str) -> None:
        referenced.add(target)
        if not store.exists(target):
            errors.append(f"error: {owner}: broken link to {what} {target}")

    for sha in shas:
        try:
            kind, data = store.read(sha)
        except GitError as e:
            errors.append(f"error: {sha}: {e}")
            continue
        if hash_bytes(kind, data) != sha:
            errors.append(f"error: {kind} {sha}: hash mismatch (object is corrupt)")
            continue
        kinds[sha] = kind
        try:
            if kind == "commit":
                c = parse_commit(data)
                need(sha, c.tree, "tree")
                for p in c.parents:
                    need(sha, p, "commit")
            elif kind == "tree":
                for e in parse_tree(data):
                    if e.kind != "commit":        # gitlinks point outside this repo
                        need(sha, e.sha, e.kind)
            elif kind == "tag":
                need(sha, parse_tag(data)[0], "object")
        except GitError as e:
            errors.append(f"error: {kind} {sha}: {e}")

    roots = list(repo.list_refs("refs/").values())
    if repo.head_sha():
        roots.append(repo.head_sha())
    for sha in roots:
        if not store.exists(sha):
            errors.append(f"error: ref points to missing object {sha}")
    reachable: set[str] = set()
    stack = [r for r in roots if store.exists(r)]
    while stack:
        sha = stack.pop()
        if sha in reachable or not store.exists(sha):
            continue
        reachable.add(sha)
        kind, data = store.read(sha)
        if kind == "commit":
            c = parse_commit(data)
            stack += [c.tree, *c.parents]
        elif kind == "tree":
            stack += [e.sha for e in parse_tree(data) if e.kind != "commit"]
        elif kind == "tag":
            stack.append(parse_tag(data)[0])
    dangling = [f"dangling {kinds[sha]} {sha}" for sha in shas
                if sha in kinds and sha not in reachable and sha not in referenced]
    return errors, dangling, len(shas)


def cmd_fsck(args) -> int:
    errors, dangling, checked = fsck(open_repo())
    for line in errors:
        err(line)
    for line in dangling:
        out(line)
    err(f"Checked {checked} objects, {len(errors)} problem(s) found")
    return 1 if errors else 0


def cmd_clone(args) -> int:
    from .clone import clone
    clone(args.url, args.directory)
    return 0


def cmd_ls_remote(args) -> int:
    from .clone import discover
    info = discover(args.url)
    for name, sha in info.refs:
        out(f"{sha}\t{name}")
    return 0
