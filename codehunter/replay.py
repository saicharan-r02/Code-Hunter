"""cherry-pick, revert and rebase: replay changes with the three-way merge engine.

All three share one idea: to "re-apply commit C on top of HEAD", merge with
    base = C's parent,  ours = HEAD,  theirs = C.
(Revert swaps base and theirs.)  A multi-step operation that stops on a conflict keeps its
to-do list in .hunt/codehunter-sequencer/state.json so --continue / --skip / --abort can resume.
"""

from __future__ import annotations

import json
import os
import shutil

from .commands import _change_rows, _status, _switch_to, open_repo, short
from . import diff as diffmod
from .errors import GitError
from .history import ancestors, commits_between
from .repo import Repository
from .util import err, out
from .workflow import _clear_merge_state, _three_way, apply_merge_result

STATE_DIR = "codehunter-sequencer"


# ---------------------------------------------------------------- helpers
def _state_path(repo: Repository) -> str:
    return os.path.join(repo.git_dir, STATE_DIR, "state.json")


def _load_state(repo: Repository) -> dict | None:
    try:
        with open(_state_path(repo)) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _save_state(repo: Repository, state: dict) -> None:
    os.makedirs(os.path.dirname(_state_path(repo)), exist_ok=True)
    with open(_state_path(repo), "w", newline="\n") as f:
        json.dump(state, f)


def _drop_state(repo: Repository) -> None:
    shutil.rmtree(os.path.join(repo.git_dir, STATE_DIR), ignore_errors=True)


def _write(repo: Repository, name: str, text: str) -> None:
    with open(os.path.join(repo.git_dir, name), "w", newline="\n", encoding="utf-8") as f:
        f.write(text)


def _expand_revs(repo: Repository, specs: list[str]) -> list[str]:
    """['A', 'B..C'] -> commit ids, oldest first within each range."""
    shas: list[str] = []
    for spec in specs:
        if ".." in spec:
            lo, _, hi = spec.partition("..")
            shas += [c for c in commits_between(repo, repo.resolve_commit(lo or "HEAD"),
                                                repo.resolve_commit(hi or "HEAD"))
                     if len(repo.read_commit(c).parents) < 2]
        else:
            shas.append(repo.resolve_commit(spec))
    return shas


def _require_clean_index(repo: Repository, verb: str) -> None:
    staged, unstaged, _untracked, unmerged = _status(repo)
    if unmerged:
        raise GitError(f"{verb} is not possible because you have unmerged files.")
    if staged:
        raise GitError(f"your local changes would be overwritten by {verb}.\n"
                       "hint: commit your changes or stash them to proceed.")


def _revert_message(c, sha: str) -> str:
    subject = c.subject
    if subject.startswith('Revert "') and subject.endswith('"'):
        head = f'Reapply "{subject[len(chr(82) + "evert " + chr(34)):-1]}"'
    else:
        head = f'Revert "{subject}"'
    return f"{head}\n\nThis reverts commit {sha}.\n"


# -------------------------------------------------------------- one replay
def _replay(repo: Repository, sha: str, reverse: bool, verb: str):
    """Merge one commit's change into HEAD (working tree + index). Returns the conflicts."""
    c = repo.read_commit(sha)
    if len(c.parents) > 1:
        raise GitError(f"commit {sha} is a merge but no -m option was given.")
    parent_flat = repo.flatten_tree(repo.read_commit(c.parents[0]).tree) if c.parents else {}
    commit_flat = repo.flatten_tree(c.tree)
    base, theirs = (commit_flat, parent_flat) if reverse else (parent_flat, commit_flat)
    label = f"{'parent of ' if reverse else ''}{short(sha)} ({c.subject})"
    head_flat = repo.head_flat()
    clean, conflicts = _three_way(repo, base, head_flat, theirs, "HEAD", label)
    index = repo.load_index()
    apply_merge_result(repo, index, head_flat, clean, conflicts, verb)
    return conflicts


def _commit_result(repo: Repository, message: str, author: str | None, log: str,
                   show: bool) -> str | None:
    """Commit the index on top of HEAD. Returns the new sha, or None if it changes nothing."""
    index = repo.load_index()
    head = repo.head_sha()
    base_flat, flat = repo.head_flat(), index.flat()
    if flat == base_flat:
        return None
    tree = repo.write_tree_from_flat(flat)
    sha = repo.create_commit(tree, [head] if head else [], message, author)
    repo.set_head_to(sha, f"{log}: {message.split(chr(10), 1)[0]}")
    if show:
        out(f"[{repo.current_branch() or 'detached HEAD'} {short(sha)}] {message.split(chr(10), 1)[0]}")
        rows = _change_rows(repo, base_flat, flat)
        if rows:
            out(diffmod.summary_line(rows))
    return sha


def _announce_conflicts(repo: Repository, conflicts: dict, sha: str, label: str) -> None:
    for path, c in sorted(conflicts.items()):
        if c.kind == "modify/delete":
            out(f"CONFLICT (modify/delete): {path} deleted in one side and modified in the other.")
        else:
            out(f"CONFLICT ({c.kind}): Merge conflict in {path}")
    err(f"error: could not apply {short(sha)}... {repo.read_commit(sha).subject}")


# ------------------------------------------------------ the shared engine
def _run(repo: Repository, state: dict) -> int:
    """Work through state['todo'] until done or a conflict stops us."""
    kind = state["kind"]
    while state["todo"]:
        sha = state["todo"][0]
        c = repo.read_commit(sha)
        reverse = kind == "revert"
        conflicts = _replay(repo, sha, reverse, kind)
        if conflicts:
            message = _revert_message(c, sha) if reverse else c.message
            _write(repo, "MERGE_MSG", message)
            _write(repo, "REVERT_HEAD" if reverse else "CHERRY_PICK_HEAD", sha + "\n")
            state["current"] = sha
            _save_state(repo, state)
            _announce_conflicts(repo, conflicts, sha, kind)
            hint = {"rebase": "git rebase --continue", "cherry-pick": "git cherry-pick --continue",
                    "revert": "git revert --continue"}[kind]
            err(f"hint: Resolve all conflicts manually, mark them as resolved with\n"
                f"hint: \"hunt add <file>\", then run \"{hint.replace('git', 'hunt')}\".\n"
                f"hint: To abort and get back to the state before, run "
                f"\"{hint.split(' --')[0].replace('git', 'hunt')} --abort\".")
            return 1
        _finish_one(repo, state, sha, c, picked_clean=True)
    return _finish_all(repo, state)


def _finish_one(repo: Repository, state: dict, sha: str, c, picked_clean: bool) -> None:
    kind = state["kind"]
    reverse = kind == "revert"
    message = _revert_message(c, sha) if reverse else c.message
    if kind == "cherry-pick" and state["opts"].get("x"):
        message = message.rstrip("\n") + f"\n\n(cherry picked from commit {sha})\n"
    log = {"revert": "revert", "cherry-pick": "cherry-pick", "rebase": "rebase (pick)"}[kind]
    author = c.author if kind != "revert" else None
    made = _commit_result(repo, message, author, log, show=kind != "rebase")
    if made is None and kind == "rebase":
        err(f"dropping {short(sha)} {c.subject} -- patch contents already upstream")
    elif made is None:
        _clear_merge_state(repo)
        raise GitError("the change is already in this branch; nothing to commit "
                       "(the previous pick is now empty).")
    _clear_merge_state(repo)
    state["todo"] = [t for t in state["todo"] if t != sha]
    state["current"] = None
    _save_state(repo, state)


def _finish_all(repo: Repository, state: dict) -> int:
    if state["kind"] == "rebase":
        new_head = repo.head_sha()
        ref = state.get("branch")
        if ref:
            repo.update_ref(ref, new_head, f"rebase (finish): {ref} onto {state['onto']}")
            repo.write_symbolic_ref("HEAD", ref)
            repo.log_head_move(new_head, new_head, f"rebase (finish): returning to {ref}")
            err(f"Successfully rebased and updated {ref}.")
        else:
            err("Successfully rebased and updated detached HEAD.")
    _drop_state(repo)
    return 0


def _continue(repo: Repository, kind: str) -> int:
    state = _load_state(repo)
    if not state or state["kind"] != kind:
        raise GitError(f"no {kind} in progress")
    index = repo.load_index()
    if index.conflicts:
        for p in sorted(index.conflicts):
            err(f"U\t{p}")
        raise GitError("you must fix the conflicts and mark them with 'add' (or 'rm') first")
    sha = state.get("current")
    if sha:
        _finish_one(repo, state, sha, repo.read_commit(sha), picked_clean=False)
    return _run(repo, state)


def _abort(repo: Repository, kind: str) -> int:
    from .workflow import abort_merge
    state = _load_state(repo)
    if not state or state["kind"] != kind:
        raise GitError(f"no {kind} in progress")
    index = repo.load_index()
    if kind == "rebase":
        orig, ref = state["orig"], state.get("branch")
        flat = repo.head_flat()
        for p in index.conflicts:
            flat.setdefault(p, ("100644", "0" * 40))
        index.conflicts.clear()
        repo.apply_tree({**index.flat(), **flat}, repo.flatten_tree(repo.read_commit(orig).tree),
                        index, force=True)
        repo.save_index(index)
        if ref:
            repo.write_symbolic_ref("HEAD", ref)
            repo.update_ref(ref, orig, "rebase (abort): returning to " + ref)
        else:
            repo.set_head_to(orig, "rebase (abort)")
        _clear_merge_state(repo)
    else:
        abort_merge(repo)
    _drop_state(repo)
    return 0


def _skip(repo: Repository, kind: str) -> int:
    state = _load_state(repo)
    if not state or state["kind"] != kind:
        raise GitError(f"no {kind} in progress")
    sha = state.get("current")
    head_flat = repo.head_flat()
    index = repo.load_index()
    old = index.flat()
    for p in index.conflicts:
        old.setdefault(p, head_flat.get(p, ("100644", "0" * 40)))
    index.conflicts.clear()
    repo.apply_tree(old, head_flat, index, force=True)
    repo.save_index(index)
    _clear_merge_state(repo)
    state["todo"] = [t for t in state["todo"] if t != sha]
    state["current"] = None
    _save_state(repo, state)
    return _run(repo, state)


def _guard_no_operation(repo: Repository) -> None:
    state = _load_state(repo)
    if state:
        raise GitError(f"a {state['kind']} is already in progress "
                       f"(use --continue, --skip or --abort)")
    if os.path.exists(os.path.join(repo.git_dir, "MERGE_HEAD")):
        raise GitError("you are in the middle of a merge; finish it first")


# ------------------------------------------------------------- commands
def _pick_or_revert(args, kind: str) -> int:
    repo = open_repo()
    if args.abort:
        return _abort(repo, kind)
    if args.skip:
        return _skip(repo, kind)
    if args.cont:
        return _continue(repo, kind)
    if not args.commits:
        raise GitError(f"{kind}: specify the commit(s) to {kind}")
    _guard_no_operation(repo)
    if not repo.head_sha():
        raise GitError(f"cannot {kind} on a branch with no commits yet")
    _require_clean_index(repo, kind)
    shas = _expand_revs(repo, args.commits)
    if not shas:
        raise GitError("empty commit set passed")
    if args.no_commit:
        if len(shas) > 1:
            raise GitError(f"{kind} --no-commit with several commits is not supported")
        sha = shas[0]
        conflicts = _replay(repo, sha, kind == "revert", kind)
        if conflicts:
            _announce_conflicts(repo, conflicts, sha, kind)
            return 1
        return 0
    state = {"kind": kind, "todo": shas, "current": None, "opts": {"x": getattr(args, "x", False)}}
    _save_state(repo, state)
    code = _run(repo, state)
    if code == 0 and os.path.isdir(os.path.join(repo.git_dir, STATE_DIR)):
        _drop_state(repo)
    return code


def cmd_cherry_pick(args) -> int:
    return _pick_or_revert(args, "cherry-pick")


def cmd_revert(args) -> int:
    return _pick_or_revert(args, "revert")


def cmd_rebase(args) -> int:
    repo = open_repo()
    if args.abort:
        return _abort(repo, "rebase")
    if args.skip:
        return _skip(repo, "rebase")
    if args.cont:
        return _continue(repo, "rebase")
    _guard_no_operation(repo)
    head, ref = repo.head_sha(), repo.head_ref()
    if not head:
        raise GitError("cannot rebase: you have no commits yet")
    staged, unstaged, _u, unmerged = _status(repo)
    if unstaged or unmerged:
        raise GitError("cannot rebase: You have unstaged changes.\nPlease commit or stash them.")
    if staged:
        raise GitError("cannot rebase: Your index contains uncommitted changes.\n"
                       "Please commit or stash them.")

    upstream_name = args.upstream
    if not upstream_name:
        branch = repo.current_branch()
        remote = branch and repo.config.get(f"branch.{branch}.remote")
        merge = branch and repo.config.get(f"branch.{branch}.merge")
        if not (remote and merge):
            raise GitError("There is no tracking information for the current branch.\n"
                           "Please specify which branch you want to rebase against.")
        upstream_name = f"{remote}/{merge[len('refs/heads/'):]}"
    upstream = repo.resolve_commit(upstream_name)
    onto = repo.resolve_commit(args.onto) if args.onto else upstream
    commits = [c for c in commits_between(repo, upstream, head)
               if len(repo.read_commit(c).parents) < 2]

    label = (ref[len("refs/heads/"):] if ref and ref.startswith("refs/heads/") else "HEAD")
    if not args.onto and upstream in ancestors(repo, head) and not args.force:
        out(f"Current branch {label} is up to date.")
        return 0
    if not args.onto and head in ancestors(repo, upstream):          # nothing of ours to replay
        _switch_to(repo, onto, None, log=False)
        state = {"kind": "rebase", "todo": [], "branch": ref, "orig": head, "onto": onto}
        repo.log_head_move(head, onto, f"rebase (start): checkout {upstream_name}")
        return _finish_all(repo, state)

    _switch_to(repo, onto, None, log=False)
    repo.log_head_move(head, onto, f"rebase (start): checkout {args.onto or upstream_name}")
    state = {"kind": "rebase", "todo": commits, "current": None, "branch": ref,
             "orig": head, "onto": onto, "opts": {}}
    _save_state(repo, state)
    return _run(repo, state)
