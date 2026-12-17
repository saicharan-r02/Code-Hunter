"""Keeping in sync with a remote: ``remote``, ``fetch`` and ``pull``."""

from __future__ import annotations

import argparse
import os

from . import config as cfgmod
from .commands import open_repo, short
from .errors import GitError
from .history import ancestors
from .repo import Repository
from .trace import explain
from .transport import discover, fetch_pack, split_credentials
from .pack import unpack_objects
from .util import err, out

HAVE_LIMIT = 256          # how many of our commits to offer the server as "common history"


# ------------------------------------------------------------ remote config
def remote_names(repo: Repository) -> list[str]:
    names = set()
    for key in repo.config.values:
        parts = key.split(".")
        if len(parts) >= 3 and parts[0] == "remote" and parts[-1] == "url":
            names.add(".".join(parts[1:-1]))
    return sorted(names)


def remote_url(repo: Repository, name: str) -> str:
    url = repo.config.get(f"remote.{name}.url")
    if url:
        return url
    if name.startswith(("http://", "https://")):          # `hunt fetch https://…` directly
        return name
    raise GitError(f"'{name}' does not appear to be a git repository\n"
                   f"(add one with: hunt remote add {name} <url>)")


def _glob_refspec(repo: Repository, name: str) -> tuple[str, str]:
    """('refs/heads/', 'refs/remotes/<name>/') from remote.<name>.fetch (default refspec if unset)."""
    spec = (repo.config.get(f"remote.{name}.fetch") or "").lstrip("+")
    src, _, dst = spec.partition(":")
    if src.endswith("/*") and dst.endswith("/*"):
        return src[:-1], dst[:-1]
    return "refs/heads/", f"refs/remotes/{name}/"


def cmd_remote(args) -> int:
    repo = open_repo()
    config_path = os.path.join(repo.git_dir, "config")
    action = args.action
    if action in (None, "show", "-v") or args.verbose:
        for name in remote_names(repo):
            url = repo.config.get(f"remote.{name}.url")
            if args.verbose:
                out(f"{name}\t{url} (fetch)\n{name}\t{url} (push)")
            else:
                out(name)
        return 0
    if action == "add":
        if len(args.rest) != 2:
            raise GitError("usage: hunt remote add <name> <url>")
        name, url = args.rest
        if name in remote_names(repo):
            raise GitError(f"remote {name} already exists.")
        cfgmod.set_value(config_path, f"remote.{name}.url", url)
        cfgmod.set_value(config_path, f"remote.{name}.fetch", f"+refs/heads/*:refs/remotes/{name}/*")
        return 0
    if action in ("remove", "rm"):
        if len(args.rest) != 1 or args.rest[0] not in remote_names(repo):
            raise GitError(f"No such remote: '{args.rest[0] if args.rest else ''}'")
        name = args.rest[0]
        cfgmod.remove_section(config_path, "remote", name)
        for ref in repo.list_refs(f"refs/remotes/{name}/"):
            repo.delete_ref(ref)
        return 0
    if action == "get-url":
        out(remote_url(repo, args.rest[0]))
        return 0
    if action == "set-url":
        if len(args.rest) != 2:
            raise GitError("usage: hunt remote set-url <name> <url>")
        if args.rest[0] not in remote_names(repo):
            raise GitError(f"No such remote '{args.rest[0]}'")
        cfgmod.set_value(config_path, f"remote.{args.rest[0]}.url", args.rest[1])
        return 0
    raise GitError(f"unknown remote command '{action}'")


# -------------------------------------------------------------------- fetch
def _haves(repo: Repository) -> list[str]:
    """Commits to tell the server we already have: all ref tips, then recent ancestors."""
    from .commands import _walk_history
    tips: list[str] = []
    for sha in repo.list_refs("refs/").values():
        try:
            tips.append(repo.peel(sha, "commit"))
        except GitError:
            pass
    head = repo.head_sha()
    if head:
        tips.append(head)
    haves, seen = [], set()
    for sha, _ in _walk_history(repo, list(dict.fromkeys(tips))):
        if sha not in seen:
            seen.add(sha)
            haves.append(sha)
            if len(haves) >= HAVE_LIMIT:
                break
    return haves


def fetch(repo: Repository, name: str, prune: bool = False, tags: bool = True,
          quiet: bool = False, url: str | None = None) -> int:
    """Download new objects from remote ``name`` and move its remote-tracking refs.

    ``url`` overrides the stored address for this one call (``adopt`` uses it to pass a password that is
    never written to the config file). Returns the number of refs that changed.
    """
    url = url or remote_url(repo, name)
    info = discover(url)
    src_prefix, dst_prefix = _glob_refspec(repo, name if name in remote_names(repo) else "origin")
    track = dst_prefix if name in remote_names(repo) else f"refs/remotes/{name.split('/')[-1]}/"

    updates: list[tuple[str, str, str | None, str]] = []      # (local ref, new sha, old sha, label)
    for ref, sha in info.refs:
        if ref.startswith(src_prefix):
            local = track + ref[len(src_prefix):]
        elif tags and ref.startswith("refs/tags/"):
            local = ref
        else:
            continue
        old = repo.read_ref(local)
        if old == sha:
            continue
        updates.append((local, sha, old, ref))

    wants = [s for s in dict.fromkeys(u[1] for u in updates) if not repo.objects.exists(s)]
    if wants:
        pack = fetch_pack(info, wants, _haves(repo))
        count = unpack_objects(pack, repo.objects)
        repo.objects.refresh()
        explain(f"inflated the pack, resolved delta chains and wrote {count} loose objects")
        missing = [s for s in wants if not repo.objects.exists(s)]
        if missing:
            raise GitError(f"server did not send object {missing[0]}")

    shown_url = split_credentials(url)[0]
    lines: list[str] = []
    for local, sha, old, ref in sorted(updates):
        is_tag = local.startswith("refs/tags/")
        label = ref[len("refs/tags/"):] if is_tag else ref[len(src_prefix):]
        dest = local[len("refs/tags/"):] if is_tag else local[len("refs/remotes/"):]
        if old is None:
            lines.append(f" * [new {'tag' if is_tag else 'branch'}]      {label} -> {dest}")
        elif is_tag:
            lines.append(f" ! [rejected]        {label} -> {dest} (would clobber existing tag)")
            continue
        else:
            forced = old not in ancestors(repo, sha) if repo.objects.exists(old) else True
            span = f"{short(old)}{'...' if forced else '..'}{short(sha)}"
            lines.append(f" {'+' if forced else ' '} {span}  {label} -> {dest}")
        repo.update_ref(local, sha)

    if prune:
        remote_branches = {track + ref[len(src_prefix):] for ref, _ in info.refs
                           if ref.startswith(src_prefix)}
        for stale in sorted(set(repo.list_refs(track)) - remote_branches):
            repo.delete_ref(stale)
            lines.append(f" - [deleted]         (none) -> {stale[len('refs/remotes/'):]}")

    if lines and not quiet:
        err(f"From {shown_url}")
        for line in lines:
            err(line)
    return len(lines)


def cmd_fetch(args) -> int:
    repo = open_repo()
    names = [args.remote] if args.remote else (
        ["origin"] if "origin" in remote_names(repo) else remote_names(repo)[:1])
    if not names:
        raise GitError("No remote repository specified. Add one with: hunt remote add origin <url>")
    for name in names:
        fetch(repo, name, prune=args.prune, tags=not args.no_tags, quiet=args.quiet)
    return 0


# --------------------------------------------------------------------- pull
def cmd_pull(args) -> int:
    from .workflow import cmd_merge
    repo = open_repo()
    branch = repo.current_branch()
    if not branch:
        raise GitError("You are not currently on a branch.")
    remote = args.remote or repo.config.get(f"branch.{branch}.remote") or "origin"
    if args.branch:
        merge_ref = f"refs/heads/{args.branch}"
    else:
        merge_ref = repo.config.get(f"branch.{branch}.merge")
        if not merge_ref:
            raise GitError(f"There is no tracking information for the current branch.\n"
                           f"Please specify which branch you want to merge with:\n"
                           f"    hunt pull {remote} <branch>")
    fetch(repo, remote, quiet=args.quiet)
    _, dst_prefix = _glob_refspec(repo, remote)
    tracking = f"{dst_prefix}{merge_ref[len('refs/heads/'):]}"
    theirs = repo.read_ref(tracking)
    if not theirs:
        raise GitError(f"couldn't find remote ref {merge_ref}")
    head = repo.head_sha()

    if not head:                                    # empty local branch: just adopt the remote tip
        from .commands import _switch_to
        _switch_to(repo, theirs, branch)             # check out first: the branch is still unborn,
        repo.update_ref(f"refs/heads/{branch}", theirs)   # so the "old" tree is empty
        return 0
    if args.ff_only and theirs != head and theirs not in ancestors(repo, head) \
            and head not in ancestors(repo, theirs):
        raise GitError("Not possible to fast-forward, aborting.")
    target = tracking[len("refs/remotes/"):]
    return cmd_merge(argparse.Namespace(abort=False, no_ff=False, message=None, target=target))
