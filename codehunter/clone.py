"""``clone``: discover the remote, fetch everything, unpack it, create refs and check out.

The network protocol lives in ``transport.py`` (shared with fetch/pull/push).
"""

from __future__ import annotations

import os
import shutil

from .errors import GitError
from .index import Index
from .pack import unpack_objects
from .repo import Repository
from .trace import explain
from .transport import (RemoteInfo, discover, extract_pack, fetch_pack,  # noqa: F401  (re-exported)
                        pkt_line, pkt_lines, split_credentials)
from .util import err

# --------------------------------------------------------------------- clone


def _default_dir(url: str) -> str:
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".git") else (name or "repo")


def clone(url: str, directory: str | None = None) -> Repository:
    info = discover(url)
    url = split_credentials(url.rstrip("/"))[0] if info.auth else url   # never store a password
    name = directory or _default_dir(url)
    target = os.path.abspath(name)
    if os.path.exists(target) and (not os.path.isdir(target) or os.listdir(target)):
        raise GitError(f"destination path '{name}' already exists and is not an empty directory.")
    err(f"Cloning into '{name}'...")

    pre_existing = os.path.isdir(target)
    try:
        return _clone_into(info, url, target)
    except BaseException:
        if not pre_existing:                 # like git, don't leave a half-made clone behind
            shutil.rmtree(target, ignore_errors=True)
        raise


def _clone_into(info: RemoteInfo, url: str, target: str) -> Repository:
    repo, _ = Repository.init(target)
    if not info.refs:
        err("warning: You appear to have cloned an empty repository.")
        return repo

    wants: list[str] = []
    for name, sha in info.refs:
        if (name == "HEAD" or name.startswith(("refs/heads/", "refs/tags/"))) and sha not in wants:
            wants.append(sha)
    pack = fetch_pack(info, wants)
    count = unpack_objects(pack, repo.objects)
    explain(f"inflated the pack, resolved delta chains and wrote {count} loose objects")
    repo.objects.refresh()

    heads = {n[len("refs/heads/"):]: s for n, s in info.refs if n.startswith("refs/heads/")}
    for branch, sha in heads.items():
        repo.update_ref(f"refs/remotes/origin/{branch}", sha)
    for name, sha in info.refs:
        if name.startswith("refs/tags/"):
            repo.update_ref(name, sha)

    default = info.default_branch
    head_sha = dict(info.refs).get("HEAD")
    if default and default in heads:
        repo.update_ref(f"refs/heads/{default}", heads[default])
        repo.write_symbolic_ref("HEAD", f"refs/heads/{default}")
        repo.write_symbolic_ref("refs/remotes/origin/HEAD", f"refs/remotes/origin/{default}")
        checkout_sha = heads[default]
    elif head_sha:                                     # detached HEAD on the remote
        with open(os.path.join(repo.git_dir, "HEAD"), "w", newline="\n") as f:
            f.write(head_sha + "\n")
        checkout_sha = head_sha
    else:
        raise GitError("remote has no HEAD to check out")
    if not repo.objects.exists(checkout_sha):
        raise GitError(f"server did not send commit {checkout_sha}")

    config = ['[remote "origin"]', f"\turl = {url}",
              "\tfetch = +refs/heads/*:refs/remotes/origin/*"]
    if default and default in heads:
        config += [f'[branch "{default}"]', "\tremote = origin", f"\tmerge = refs/heads/{default}"]
    with open(os.path.join(repo.git_dir, "config"), "a", newline="\n") as f:
        f.write("\n".join(config) + "\n")

    # Check out the commit: every blob in its tree, recursively, plus the index.
    commit_sha = repo.peel(checkout_sha, "commit")
    flat = repo.flatten_tree(repo.read_commit(commit_sha).tree)
    index = Index()
    repo.apply_tree({}, flat, index)
    repo.save_index(index)
    return repo
