"""undo: take back the last thing you did to your history.

    hunt undo            undo the most recent operation
    hunt undo --list     show the recent operations (what `undo` would act on is #1)
    hunt undo --dry-run  say what would happen, change nothing

It works from the reflog, so it covers every command that moves HEAD: commit, amend, merge,
pull, reset, rebase, cherry-pick, revert, stash pop, checkout/switch ...

* undoing a **commit** (or amend) keeps your work: the changes come back *staged*, so you can
  fix the message or add a forgotten file and commit again;
* undoing a **checkout/switch** goes back to where you were;
* undoing anything else (merge, pull, reset, rebase ...) restores the files too, and refuses if
  that would overwrite changes you have not committed.

`undo` is itself recorded, so running `hunt undo` twice puts things back the way they were.
"""

from __future__ import annotations

import os

from .commands import _check_no_local_changes, _switch_to, open_repo, short
from .errors import GitError
from .repo import ZERO, Repository
from .util import out

_BUSY = [("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"),
         ("codehunter-sequencer", "rebase/cherry-pick/revert")]


def operations(repo: Repository) -> list[tuple[str, str, str]]:
    """[(old, new, message)] for every recorded move of HEAD, newest first."""
    return [(old, new, msg) for old, new, _who, msg in reversed(repo.read_reflog("HEAD"))]


def _kind(message: str) -> str:
    head = message.split(":", 1)[0]
    if head.startswith("commit"):
        return "commit"
    if head.startswith("checkout"):
        return "checkout"
    if head.startswith("undo"):
        return "undo-soft" if message.startswith("undo (kept changes)") else "undo"
    return "other"


def _group(ops: list[tuple[str, str, str]]) -> tuple[str, str, str]:
    """The newest operation as one unit. A rebase writes a start, one entry per replayed commit and a
    finish; undoing "the rebase" means going back to where its first entry started."""
    old, new, message = ops[0]
    if message.startswith("rebase"):
        i = 0
        while i + 1 < len(ops) and ops[i + 1][2].startswith("rebase"):
            i += 1
        return ops[i][0], new, f"rebase ({i + 1} step{'s' if i else ''})" if i else message
    return old, new, message


def _label(old: str, new: str, message: str) -> str:
    arrow = f"{short(old) if old != ZERO else '(none)'} → {short(new)}"
    return f"{message}   [{arrow}]"


def cmd_undo(args) -> int:
    repo = open_repo()
    ops = operations(repo)
    if args.list:
        if not ops:
            out("Nothing has been recorded yet.")
        for n, (old, new, msg) in enumerate(ops[:args.limit], 1):
            out(f"{n:>3}  {_label(old, new, msg)}")
        return 0
    if not ops:
        raise GitError("nothing to undo: no operations are recorded yet")
    for name, what in _BUSY:
        if os.path.exists(os.path.join(repo.git_dir, name)):
            raise GitError(f"a {what} is in progress; finish it (or abort it) before using undo")
    old, new, message = _group(ops)
    kind = _kind(message)
    if repo.head_sha() != ops[0][1]:
        raise GitError("HEAD has moved since the last recorded operation; use `hunt reflog` to find where to go")

    if kind == "checkout":
        if args.dry_run:
            out(f"Would go back: {_label(old, new, message)}")
            return 0
        _undo_checkout(repo, old, message)
        return 0
    if old == ZERO:
        raise GitError("cannot undo the very first commit this way (there is nothing before it)")
    target = repo.resolve_commit(old)
    soft = kind in ("commit", "undo-soft")
    if args.dry_run:
        out(f"Would move {repo.current_branch() or 'HEAD'} back to {short(target)} and "
            f"{'keep your changes staged' if soft else 'restore the files'}: {_label(old, new, message)}")
        return 0
    if soft:
        repo.set_head_to(target, f"undo (kept changes): {message}")
        out(f"Undid: {message}\n{repo.current_branch() or 'HEAD'} is back at {short(target)}; "
            "your changes are staged and ready to commit again.")
        return 0
    index = repo.load_index()
    now_flat = repo.head_flat()
    then_flat = repo.flatten_tree(repo.read_commit(target).tree)
    _check_no_local_changes(repo, index, now_flat, then_flat, "undo")
    repo.apply_tree(now_flat, then_flat, index)
    repo.save_index(index)
    repo.set_head_to(target, f"undo: {message}")
    out(f"Undid: {message}\n{repo.current_branch() or 'HEAD'} is back at {short(target)}.")
    return 0


def _undo_checkout(repo: Repository, old: str, message: str) -> None:
    """`checkout: moving from X to Y` -> go back to X (a branch name, or a short commit id)."""
    prefix = "checkout: moving from "
    if not message.startswith(prefix) or " to " not in message:
        raise GitError("cannot work out where to go back to; use `hunt switch -` or `hunt reflog`")
    origin = message[len(prefix):].rsplit(" to ", 1)[0]
    branch_sha = repo.read_ref(f"refs/heads/{origin}")
    if branch_sha:
        _switch_to(repo, branch_sha, origin)
        out(f"Undid: {message}\nBack on branch '{origin}'.")
    else:
        _switch_to(repo, repo.resolve_commit(old), None)
        out(f"Undid: {message}\nBack at {short(old)} (detached HEAD).")
