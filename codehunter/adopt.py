"""``adopt``: give a project folder that already has its files its own hunt repository (the ``.hunt`` folder).

Use it when the project's history lives on a remote (GitHub, say) and the folder was made some other way, for
example with real git. It never reads, writes or lists a ``.git`` folder, and it never changes a project file:

1. create ``.hunt`` here,
2. remember the remote as ``origin`` and download its history,
3. point the local branch at the remote branch and stage that commit (a "mixed reset"),

so ``hunt status`` afterwards shows only what really differs between your files and the remote commit.
"""

from __future__ import annotations

import os
import shutil

from . import config as cfgmod
from . import remote
from .commands import short
from .errors import GitError
from .index import Index, IndexEntry
from .repo import Repository, repo_dirname
from .transport import discover, split_credentials
from .util import err, out


def cmd_adopt(args) -> int:
    folder = os.path.abspath(args.directory or ".")
    if not os.path.isdir(folder):
        raise GitError(f"'{args.directory}' is not a folder")
    name = repo_dirname()
    own = os.path.join(folder, name)
    if os.path.exists(own):
        raise GitError(f"{name} already exists in {folder}: this folder already has a hunt repository, "
                       f"so there is nothing to adopt. (To see its remote: hunt remote -v)")

    info = discover(args.url)                      # ask the remote first: a wrong URL must leave nothing behind
    url = split_credentials(args.url.rstrip("/"))[0] if info.auth else args.url
    heads = {n[len("refs/heads/"):]: s for n, s in info.refs if n.startswith("refs/heads/")}
    if not heads:
        raise GitError("the remote has no commits yet, so there is nothing to adopt. "
                       "Start fresh instead: hunt init, then hunt remote add origin <url>")
    branch = args.branch or info.default_branch or ("main" if "main" in heads else sorted(heads)[0])
    if branch not in heads:
        raise GitError(f"the remote has no branch '{branch}'. It has: {', '.join(sorted(heads))}")

    try:
        repo, _ = Repository.init(folder, branch=branch)
        config_path = os.path.join(repo.git_dir, "config")
        cfgmod.set_value(config_path, "remote.origin.url", url)
        cfgmod.set_value(config_path, "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        repo._config = None                        # the config file changed: read it again
        remote.fetch(repo, "origin", quiet=True, url=args.url)   # args.url may hold a password: it is used, never stored

        tip = repo.read_ref(f"refs/remotes/origin/{branch}")
        if not tip or not repo.objects.exists(tip):
            raise GitError(f"the download did not bring commit {tip or branch}")
        tip = repo.peel(tip, "commit")
        repo.update_ref(f"refs/heads/{branch}", tip, f"adopt: start from origin/{branch}")
        repo.write_symbolic_ref("refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}")
        cfgmod.set_value(config_path, f"branch.{branch}.remote", "origin")
        cfgmod.set_value(config_path, f"branch.{branch}.merge", f"refs/heads/{branch}")
        repo._config = None

        # Mixed reset: the staging area becomes that commit. The files on disk are not touched.
        flat = repo.flatten_tree(repo.read_commit(tip).tree)
        index = Index()
        index.entries = {p: IndexEntry(p, sha, int(mode, 8)) for p, (mode, sha) in flat.items()}
        repo.save_index(index)
    except BaseException:
        shutil.rmtree(own, ignore_errors=True)     # only the folder this command just made
        raise

    same = changed = missing = 0
    for entry in index.entries.values():
        state = repo.file_state(entry, index.mtime_ns)
        if state == "ok":
            same += 1
        elif state == "deleted":
            missing += 1
        else:
            changed += 1
    out(f"Adopted {folder}")
    out(f"  repository: {own}   (the {name} folder is hunt's own; no .git folder was read or changed)")
    out(f"  remote:     origin = {url}")
    out(f"  branch:     {branch}, at {short(tip)} {repo.read_commit(tip).subject}")
    out(f"  files:      {same} same as that commit, {changed} different, {missing} missing")
    if changed or missing:
        err("Run `hunt status` to see them. Nothing was overwritten.")
    else:
        out("Run `hunt status`: it should say the working tree is clean.")
    return 0
