"""Small commands for asking questions about history and refs, and for exporting a snapshot.

merge-base · rev-list · show-ref · symbolic-ref · update-ref · count-objects · check-ignore ·
version · archive.  Every one is compared with real git in tests/test_refcmds.py.
"""

from __future__ import annotations

import io
import os
import re
import sys
import tarfile
import time
import zipfile

from . import __version__
from .commands import _walk_history, open_repo, rel_paths
from .errors import GitError
from .history import ancestors, is_ancestor, merge_bases
from .objects import parse_tree, split_ident
from .repo import ZERO, check_ref_name, is_dotgit
from .util import out, quote_path

HEX40 = re.compile(r"[0-9a-f]{40}")


# --------------------------------------------------------------- merge-base
def cmd_merge_base(args) -> int:
    """The newest commit both histories share: where two branches forked."""
    repo = open_repo()
    if args.is_ancestor:
        if len(args.commits) != 2:
            raise GitError("--is-ancestor takes exactly two commits")
        old, new = (repo.resolve_commit(c) for c in args.commits)
        return 0 if is_ancestor(repo, old, new) else 1
    if len(args.commits) != 2:
        raise GitError("merge-base takes exactly two commits")
    a, b = (repo.resolve_commit(c) for c in args.commits)
    bases = merge_bases(repo, a, b)
    bases.sort(key=lambda c: (-split_ident(repo.read_commit(c).committer)[2], c))
    if not bases:
        return 1
    for sha in (bases if args.all else bases[:1]):
        out(sha)
    return 0


# ----------------------------------------------------------------- rev-list
def _parse_specs(repo, specs: list[str]) -> tuple[list[str], list[str]]:
    """Turn 'a', '^a', 'a..b' into (commits to include, commits to exclude)."""
    include, exclude = [], []
    for spec in specs:
        if "..." in spec:
            raise GitError("symmetric differences (a...b) are not supported; use `a..b`")
        if ".." in spec:
            left, _, right = spec.partition("..")
            exclude.append(repo.resolve_commit(left or "HEAD"))
            include.append(repo.resolve_commit(right or "HEAD"))
        elif spec.startswith("^"):
            exclude.append(repo.resolve_commit(spec[1:]))
        else:
            include.append(repo.resolve_commit(spec))
    return include, exclude


def cmd_rev_list(args) -> int:
    """List commit ids, newest first. `a..b` means 'reachable from b but not from a'."""
    repo = open_repo()
    specs = list(args.revs)
    include, exclude = _parse_specs(repo, specs)
    if args.all:
        include += [repo.peel(s, "commit") for s in repo.list_refs("refs/").values()]
        head = repo.head_sha()
        if head:
            include.append(head)
    if not include:
        if specs:                                   # only ^exclusions given: nothing to list
            return 0
        head = repo.head_sha()
        if not head:
            raise GitError("your current branch does not have any commits yet")
        include = [head]
    hidden: set[str] = set()
    for sha in exclude:
        hidden |= ancestors(repo, sha)
    shown = []
    for sha, commit in _walk_history(repo, list(dict.fromkeys(include))):
        if sha in hidden:
            continue
        if args.merges and len(commit.parents) < 2:
            continue
        if args.no_merges and len(commit.parents) > 1:
            continue
        shown.append(sha)
    if args.max_count is not None:
        shown = shown[:args.max_count]
    if args.count:
        out(str(len(shown)))
        return 0
    if args.reverse:
        shown.reverse()
    for sha in shown:
        out(sha)
    return 0


# ----------------------------------------------------------------- show-ref
def cmd_show_ref(args) -> int:
    """Every ref and the commit it points at."""
    repo = open_repo()
    rows: list[tuple[str, str]] = []
    if args.head:
        head = repo.head_sha()
        if head:
            rows.append(("HEAD", head))
    refs = repo.list_refs("refs/")
    for name, sha in refs.items():
        if args.heads or args.tags:
            if not ((args.heads and name.startswith("refs/heads/")) or (args.tags and name.startswith("refs/tags/"))):
                continue
        rows.append((name, sha))
    if args.patterns:
        def wanted(name: str) -> bool:
            return any(name == p or name.endswith("/" + p) for p in args.patterns)
        rows = [r for r in rows if wanted(r[0])]
    if args.verify:
        rows = [r for r in rows if r[0] in args.patterns or r[0] == "HEAD"]
        if not rows:
            if not args.quiet:
                raise GitError(f"'{args.patterns[0] if args.patterns else ''}' - not a valid ref")
            return 1
    if not rows:
        return 1
    if args.quiet:
        return 0
    width = args.hash or 40                       # -s alone is the full id; -s=N abbreviates
    for name, sha in rows:
        out(f"{sha[:width]}" if args.hash is not None else f"{sha} {name}")
        if args.dereference and repo.objects.exists(sha) and repo.objects.read(sha)[0] == "tag":
            peeled = repo.peel(sha, "commit")
            out(f"{peeled[:width]}" if args.hash is not None else f"{peeled} {name}^{{}}")
    return 0


# ------------------------------------------------------------- symbolic-ref
def cmd_symbolic_ref(args) -> int:
    """Read or change what HEAD (or another symbolic ref) points to."""
    repo = open_repo()
    name = args.name
    path = os.path.join(repo.git_dir, name)
    if args.delete:
        if not os.path.isfile(path):
            raise GitError(f"No such ref: {name}")
        os.unlink(path)
        return 0
    if args.target:
        if not args.target.startswith("refs/"):
            raise GitError(f"Refusing to point {name} outside of refs/")
        check_ref_name(args.target)
        old = repo.head_sha() if name == "HEAD" else None
        repo.write_symbolic_ref(name, args.target)
        if name == "HEAD" and args.message:
            repo.log_head_move(old, repo.read_ref(args.target) or ZERO, args.message)
        return 0
    try:
        with open(path) as f:
            content = f.read().strip()
    except OSError:
        raise GitError(f"No such ref: {name}") from None
    if not content.startswith("ref: "):
        if args.quiet:
            return 1
        raise GitError(f"ref {name} is not a symbolic ref")
    target = content[5:].strip()
    if args.short:
        for prefix in ("refs/heads/", "refs/tags/", "refs/remotes/", "refs/"):
            if target.startswith(prefix):
                target = target[len(prefix):]
                break
    out(target)
    return 0


# --------------------------------------------------------------- update-ref
def cmd_update_ref(args) -> int:
    """Move (or delete) a ref, optionally only if it still holds the value you expect."""
    repo = open_repo()
    name = args.ref
    if name == "HEAD" and repo.head_ref():
        name = repo.head_ref()                           # HEAD is a pointer: move what it points at
    if args.delete:
        expected = args.value                             # in delete mode the 2nd positional is the old value
        current = repo.read_ref(name)
        if current is None:
            raise GitError(f"cannot lock ref '{name}': unable to resolve reference '{name}'")
        if expected and current != repo.resolve(expected):
            raise GitError(f"cannot lock ref '{name}': is at {current} but expected {repo.resolve(expected)}")
        repo.delete_ref(name)
        return 0
    if not args.value:
        raise GitError("usage: update-ref [-d] <ref> <new-value> [<old-value>]")
    new = repo.resolve(args.value)
    if args.old is not None:
        current = repo.read_ref(name) or ZERO
        expected = ZERO if set(args.old) == {"0"} else repo.resolve(args.old)
        if current != expected:
            raise GitError(f"cannot lock ref '{name}': is at {current} but expected {expected}")
    if name.startswith("refs/heads/") and repo.objects.read(new)[0] != "commit":
        raise GitError(f"trying to write non-commit object {new} to branch '{name}'")
    if name == "HEAD":                                    # detached HEAD
        repo.set_head_to(new, args.message)
    else:
        repo.update_ref(name, new, args.message)
    return 0


# ------------------------------------------------------------ count-objects
def _kib(path: str) -> int:
    st = os.stat(path)
    return st.st_blocks * 512


def cmd_count_objects(args) -> int:
    """How many loose objects there are and how much disk they use."""
    repo = open_repo()
    objdir = os.path.join(repo.git_dir, "objects")
    count = size = 0
    for sub in os.listdir(objdir) if os.path.isdir(objdir) else []:
        if len(sub) == 2 and all(c in "0123456789abcdef" for c in sub):
            d = os.path.join(objdir, sub)
            for f in os.listdir(d):
                if len(f) == 38:
                    count += 1
                    size += _kib(os.path.join(d, f))
    if not args.verbose:
        out(f"{count} objects, {size // 1024} kilobytes")
        return 0
    in_pack = packs = pack_size = 0
    pack_dir = os.path.join(objdir, "pack")
    for f in sorted(os.listdir(pack_dir)) if os.path.isdir(pack_dir) else []:
        if f.endswith(".idx"):
            packs += 1
            with open(os.path.join(pack_dir, f), "rb") as fh:
                fh.seek(8 + 255 * 4)
                in_pack += int.from_bytes(fh.read(4), "big")
            pack_size += _kib(os.path.join(pack_dir, f))
            pack = os.path.join(pack_dir, f[:-4] + ".pack")
            if os.path.exists(pack):
                pack_size += _kib(pack)
    out(f"count: {count}")
    out(f"size: {size // 1024}")
    out(f"in-pack: {in_pack}")
    out(f"packs: {packs}")
    out(f"size-pack: {pack_size // 1024}")
    out("prune-packable: 0")
    out("garbage: 0")
    out("size-garbage: 0")
    return 0


# ------------------------------------------------------------ check-ignore
def cmd_check_ignore(args) -> int:
    """Which of these paths does .gitignore ignore? (Tracked files are never reported.)"""
    repo = open_repo()
    paths = list(args.paths)
    if args.stdin:
        paths += [line.rstrip("\n") for line in sys.stdin if line.strip()]
    if not paths:
        raise GitError("no path specified")
    tracked = set(repo.load_index().entries)
    hit = False
    for raw, rel in zip(paths, rel_paths(repo, paths)):
        if not rel or rel in tracked or any(is_dotgit(part) for part in rel.split("/")):
            continue
        if repo.ignore.is_ignored(rel, os.path.isdir(repo.abs_path(rel))):
            hit = True
            if not args.quiet:
                out(quote_path(raw))
    return 0 if hit else 1


# ------------------------------------------------------------------ version
def cmd_version(args) -> int:
    out(f"hunt version {__version__}")
    return 0


# ------------------------------------------------------------------ archive
_TAR_FORMATS = {"tar": "", "tar.gz": "gz", "tgz": "gz"}


def _guess_format(fmt: str | None, output: str | None) -> str:
    if fmt:
        if fmt not in ("tar", "tar.gz", "tgz", "zip"):
            raise GitError(f"Unknown archive format '{fmt}'")
        return fmt
    name = (output or "").lower()
    for suffix, label in ((".tar.gz", "tar.gz"), (".tgz", "tgz"), (".zip", "zip"), (".tar", "tar")):
        if name.endswith(suffix):
            return label
    return "tar"


def cmd_archive(args) -> int:
    """Pack a snapshot (a branch, tag or commit) into a .tar, .tar.gz or .zip - no history, no .git."""
    repo = open_repo()
    fmt = _guess_format(args.format, args.output)
    sha = repo.resolve(args.treeish)
    commit_time = int(time.time())
    commit_id = None
    if repo.objects.read(sha)[0] in ("commit", "tag"):
        try:
            commit_id = repo.peel(sha, "commit")
            commit_time = split_ident(repo.read_commit(commit_id).committer)[2]
        except GitError:
            commit_id = None                              # a tag that points straight at a tree
    tree = repo.resolve_tree(args.treeish)
    prefix = args.prefix or ""
    wanted = [p.strip("/") for p in rel_paths(repo, args.paths)] if args.paths else []

    entries: list[tuple[str, str, str]] = []          # (path, mode, blob sha); dirs have mode '40000'

    def walk(tree_sha: str, base: str) -> None:
        for e in parse_tree(repo.objects.read(tree_sha)[1]):
            path = f"{base}{e.name}"
            if wanted and not any(path == w or path.startswith(w + "/") or w.startswith(path + "/") for w in wanted):
                continue
            if e.is_tree:
                entries.append((path + "/", "40000", e.sha))
                walk(e.sha, path + "/")
            elif e.mode.startswith("16"):             # submodule commit: nothing to pack
                continue
            else:
                if wanted and not any(path == w or path.startswith(w + "/") for w in wanted):
                    continue
                entries.append((path, e.mode, e.sha))

    walk(tree, "")
    if args.paths and not entries:
        raise GitError(f"pathspec '{args.paths[0]}' did not match any files")
    buffer = io.BytesIO()
    level = args.level if args.level is not None else 6
    if fmt == "zip":
        _write_zip(repo, buffer, entries, prefix, commit_time, commit_id, level)
    else:
        _write_tar(repo, buffer, entries, prefix, commit_time, commit_id, _TAR_FORMATS[fmt], level)
    data = buffer.getvalue()
    if args.output:
        with open(args.output, "wb") as f:
            f.write(data)
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    return 0


def _write_tar(repo, buffer, entries, prefix, mtime, commit_id, compression, level) -> None:
    kwargs = {"fileobj": buffer, "format": tarfile.PAX_FORMAT}
    if commit_id:
        kwargs["pax_headers"] = {"comment": commit_id}           # same marker git writes
    mode = "w:gz" if compression == "gz" else "w"
    if compression == "gz":
        kwargs["compresslevel"] = level
    with tarfile.open(mode=mode, **kwargs) as tar:
        if prefix.strip("/"):
            _tar_dir(tar, prefix.rstrip("/") + "/", mtime)
        for path, file_mode, sha in entries:
            name = prefix + path
            if file_mode == "40000":
                _tar_dir(tar, name, mtime)
                continue
            data = repo.objects.read(sha)[1]
            info = tarfile.TarInfo(name)
            info.mtime = mtime
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            if file_mode == "120000":
                info.type = tarfile.SYMTYPE
                info.linkname = data.decode("utf-8", "surrogateescape")
                info.mode = 0o777
                tar.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o775 if file_mode == "100755" else 0o664
                tar.addfile(info, io.BytesIO(data))


def _tar_dir(tar, name: str, mtime: int) -> None:
    info = tarfile.TarInfo(name if name.endswith("/") else name + "/")
    info.type = tarfile.DIRTYPE
    info.mode = 0o775
    info.mtime = mtime
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    tar.addfile(info)


def _write_zip(repo, buffer, entries, prefix, mtime, commit_id, level) -> None:
    stamp = time.gmtime(mtime)[:6]
    stamp = (max(stamp[0], 1980),) + stamp[1:]
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=level) as zf:
        if commit_id:
            zf.comment = commit_id.encode()
        if prefix.strip("/"):
            _zip_dir(zf, prefix.rstrip("/") + "/", stamp)
        for path, file_mode, sha in entries:
            name = prefix + path
            if file_mode == "40000":
                _zip_dir(zf, name, stamp)
                continue
            data = repo.objects.read(sha)[1]
            info = zipfile.ZipInfo(name, stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3                               # unix: lets the mode bits survive
            if file_mode == "120000":
                info.external_attr = (0o120777) << 16
            else:
                info.external_attr = (0o100775 if file_mode == "100755" else 0o100664) << 16
            zf.writestr(info, data)


def _zip_dir(zf, name: str, stamp) -> None:
    info = zipfile.ZipInfo(name if name.endswith("/") else name + "/", stamp)
    info.create_system = 3
    info.external_attr = (0o40775 << 16) | 0x10
    zf.writestr(info, b"")
