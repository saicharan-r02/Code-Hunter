"""What starts a review: a GitHub push webhook, a git hook, or a person typing a command.

* Webhook: ``POST /webhook/github`` on ``hunt serve``. The body is checked against the ``X-Hub-Signature-256``
  header (HMAC-SHA256 with your secret) before anything else happens. The repository is then brought up to date
  with *codehunter's own* ``fetch`` and the pushed commit is reviewed.
* Hook: ``hunt auto on`` writes ``.hunt/hooks/post-commit``; codehunter runs it after every commit.
* By hand: ``hunt review``.

All three end in ``pipeline.start_review``, which reprocesses only the files that changed.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import subprocess

from . import hooks
from . import pipeline
from .settings import Settings

ZERO = "0" * 40
HOOK_MARK = "# installed by `codehunter auto on`"     # an identifier found inside hook files: keep it, older hooks carry it


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """GitHub signs the raw request body: ``sha256=<hex hmac>``. Compared in constant time."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ registered repositories
def register_repo(store, path: str, remote: str = "", branch: str = "") -> dict:
    """Remember a working copy; ``remote`` is the GitHub ``owner/name`` that pushes will arrive for."""
    from .repo import Repository
    from . import indexer
    repo = Repository.discover(path)
    repo_id = indexer.repo_id_for(repo)
    store.register_repo(repo_id, repo.work_tree, os.path.basename(repo.work_tree))
    if remote:
        store.set_meta(f"remote:{remote.lower()}", repo.work_tree)
    if branch:
        store.set_meta(f"branch:{repo_id}", branch)
    return {"id": repo_id, "path": repo.work_tree, "remote": remote, "branch": branch or repo.current_branch() or ""}


def find_repo(store, payload: dict) -> str | None:
    """The local folder that belongs to the repository a push event is about."""
    info = payload.get("repository") or {}
    full = (info.get("full_name") or "").lower()
    if full and store.get_meta(f"remote:{full}"):
        return store.get_meta(f"remote:{full}")
    return None


def handle_push(payload: dict, settings: Settings | None = None, fetch: bool = True) -> dict:
    """React to a GitHub push event. Returns what was done (it never raises for an uninteresting event)."""
    s = settings or Settings.from_env()
    rt = pipeline.get_runtime(s)
    path = find_repo(rt.store, payload)
    if path is None:
        return {"status": "ignored", "reason": "this repository is not registered (hunt watch <path> --remote owner/name)"}
    after = payload.get("after") or ""
    if not after or after == ZERO or payload.get("deleted"):
        return {"status": "ignored", "reason": "a branch was deleted"}
    from .repo import Repository
    from . import indexer
    repo = Repository(path)
    ref = payload.get("ref", "")
    branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ""
    wanted = rt.store.get_meta(f"branch:{indexer.repo_id_for(repo)}") or (payload.get("repository") or {}).get("default_branch") or "main"
    if branch and branch != wanted:
        return {"status": "ignored", "reason": f"push to '{branch}', only '{wanted}' is reviewed"}
    if fetch:
        proc = subprocess.run([*hooks.codehunter_command(), "fetch", "-q"], cwd=path, capture_output=True, text=True)
        if proc.returncode != 0:
            return {"status": "error", "reason": "hunt fetch failed: " + (proc.stderr.strip() or proc.stdout.strip())[:300]}
    try:
        repo.resolve_commit(after)
    except Exception:
        return {"status": "error", "reason": f"commit {after[:10]} is not in {path} even after fetching"}
    info = pipeline.start_review(path, rev=after, settings=s)
    return {"status": "queued", "run": info["run"], "commit": info["commit"], "files": info["files"], "queued": info["queued"],
            "reused": info["reused"], "executor": info["executor"]}


# ------------------------------------------------------------------ git hook
def hook_path(repo) -> str:
    return hooks.hook_path(repo, "post-commit")


def hook_script() -> str:
    cmd = " ".join('"%s"' % part.replace("\\", "/") for part in hooks.codehunter_command())
    return f"#!/bin/sh\n{HOOK_MARK}\n{cmd} review --quiet --background || true\n"


def install_hook(repo) -> str:
    return hooks.install_hook(repo, "post-commit", hook_script(), HOOK_MARK, "CodeHunter")


def uninstall_hook(repo) -> bool:
    return hooks.uninstall_hook(repo, "post-commit", HOOK_MARK, "CodeHunter")


def hook_installed(repo) -> bool:
    return hooks.has_hook(repo, "post-commit", HOOK_MARK)


def spawn_background(args: list[str], log_path: str) -> int:
    """Start ``codehunter ...`` detached from this process (so a commit does not wait for the review)."""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "ab")
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([*hooks.codehunter_command(), *args], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs)
    return proc.pid
