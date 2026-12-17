"""bisect: find the commit that broke something by binary search through history.

You say "this commit is bad, that older one was good"; codehunter checks out a commit halfway between
them, you (or a script) say good/bad, and the range halves until one commit is left.

    hunt bisect start <bad> <good>     begin (or: start, then `bad` / `good`)
    hunt bisect good | bad | skip      judge the commit that is checked out
    hunt bisect run <command...>       let a command judge: exit 0 = good, 1-127 = bad, 125 = skip
    hunt bisect reset                  go back to where you started

The state lives in .hunt/BISECT_START, .hunt/BISECT_LOG and refs/bisect/*.
"""

from __future__ import annotations

import os
import shlex
import subprocess

from . import diff as diffmod
from .commands import _print_commit, _switch_to, _tree_versions, open_repo, short
from .errors import GitError
from .history import ancestors, merge_bases, topo_order
from .repo import Repository
from .util import err, out

START, LOG = "BISECT_START", "BISECT_LOG"
_BIG = 20000            # beyond this, pick from the first-parent chain: still correct, just less even


def _path(repo: Repository, name: str) -> str:
    return os.path.join(repo.git_dir, name)


def _active(repo: Repository) -> bool:
    return os.path.exists(_path(repo, START))


def _log(repo: Repository, line: str) -> None:
    with open(_path(repo, LOG), "a", newline="\n") as f:
        f.write(line + "\n")


def _clear_refs(repo: Repository) -> None:
    for name in list(repo.list_refs("refs/bisect/")):
        repo.delete_ref(name)


class Verdicts:
    """What has been decided so far: one bad commit, any number of good and skipped ones."""

    def __init__(self, repo: Repository):
        refs = repo.list_refs("refs/bisect/")
        self.bad = refs.get("refs/bisect/bad")
        self.good = [s for n, s in refs.items() if n.startswith("refs/bisect/good-")]
        self.skip = {s for n, s in refs.items() if n.startswith("refs/bisect/skip-")}


def estimate_steps(total: int) -> int:
    """git's own estimate of how many more good/bad answers will be needed."""
    if total < 3:
        return 0
    n = total.bit_length() - 1
    e = 1 << n
    return n if e < 3 * (total - e) else n - 1


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _midpoint(repo: Repository, candidates: set[str], bad: str, skip: set[str]):
    """Choose the commit that splits ``candidates`` most evenly.

    A commit's *weight* is how many candidates are its ancestors (itself included). Testing a
    commit of weight w settles either w commits (if good) or total-w (if bad), so the best pick
    has weight closest to total/2. Returns (commit, weight) or None if only skipped ones remain.
    """
    total = len(candidates)
    order = topo_order(repo, candidates)                      # parents first
    if total > _BIG:                                          # keep memory sane on huge ranges
        chain, c = [], bad
        while c in candidates:
            chain.append(c)
            parents = [p for p in repo.read_commit(c).parents if p in candidates]
            c = parents[0] if parents else ""
        order = list(reversed(chain))
        weights = {c: i + 1 for i, c in enumerate(order)}
    else:
        index = {c: i for i, c in enumerate(order)}
        bits: dict[str, int] = {}
        for c in order:
            b = 1 << index[c]
            for p in repo.read_commit(c).parents:
                if p in bits:
                    b |= bits[p]
            bits[c] = b
        weights = {c: b.bit_count() for c, b in bits.items()}
    in_range = {c: [p for p in repo.read_commit(c).parents if p in candidates] for c in order}
    if not skip:
        # git's shortcut: the first commit (merges first, then single-parent ones, each in
        # oldest-first order) whose weight is within one of half the range. Commits with no
        # parent inside the range are never taken by the shortcut.
        for group in ([c for c in order if len(in_range[c]) >= 2], [c for c in order if len(in_range[c]) == 1]):
            for c in group:
                if abs(2 * weights[c] - total) <= 1 and c != bad:
                    return c, weights[c]
    best, best_distance = None, -1
    for c in order:                                           # otherwise the first with the best split
        if c == bad or c in skip:
            continue
        distance = min(weights[c], total - weights[c])
        if distance > best_distance:
            best, best_distance = c, distance
    return (best, weights[best]) if best else None


def _report_first_bad(repo: Repository, sha: str) -> None:
    commit = repo.read_commit(sha)
    out(f"{sha} is the first bad commit")
    _print_commit(sha, commit)
    new = repo.flatten_tree(commit.tree)
    old = repo.flatten_tree(repo.read_commit(commit.parents[0]).tree) if commit.parents else {}
    oldv, newv = _tree_versions(repo, old), _tree_versions(repo, new)
    rows = []
    for path in sorted(oldv.keys() | newv.keys()):
        a, b = oldv.get(path), newv.get(path)
        if a and b and a.sha == b.sha and a.mode == b.mode:
            continue
        ins, dels, binary = diffmod.count_changes(a, b)
        rows.append((path, ins, dels, binary))
    if rows:
        out()
        for line in diffmod.stat_lines(rows):
            out(line)
        for path in sorted(newv.keys() - oldv.keys()):
            out(f" create mode {newv[path].mode} {path}")
        for path in sorted(oldv.keys() - newv.keys()):
            out(f" delete mode {oldv[path].mode} {path}")


def step(repo: Repository) -> str:
    """Look at the verdicts so far and either check out the next commit to test or report the answer.

    Returns "waiting", "testing", "found" or "stuck" (only skipped commits left)."""
    v = Verdicts(repo)
    if not v.bad and not v.good:
        out("status: waiting for both good and bad commits")
        return "waiting"
    if not v.bad:
        out("status: waiting for bad commit, 1 good commit known" if len(v.good) == 1
            else f"status: waiting for bad commit, {len(v.good)} good commits known")
        return "waiting"
    if not v.good:
        out("status: waiting for good commit(s), bad commit known")
        return "waiting"

    from_bad = ancestors(repo, v.bad)
    for g in v.good:
        if v.bad in ancestors(repo, g) and g != v.bad:
            raise GitError(f"The merge base {short(v.bad)} is bad.\nThis means the bug has been fixed between "
                           f"{short(v.bad)} and [{short(g)}].\n(Did you mix up good and bad?)")
        if g not in from_bad:                                 # the fork point must be tested first
            for m in merge_bases(repo, v.bad, g):
                if m not in v.good and m not in v.skip:
                    return _checkout_for_testing(repo, m, 0, 0, "Bisecting: a merge base must be tested")
    done: set[str] = set()
    for g in v.good:
        done |= ancestors(repo, g)
    candidates = from_bad - done
    if not candidates:
        raise GitError("the same commit is marked both bad and good; nothing is left to search")
    if candidates == {v.bad}:
        _report_first_bad(repo, v.bad)
        return "found"
    pick = _midpoint(repo, candidates, v.bad, v.skip)
    if pick is None:
        out("There are only 'skip'ped commits left to test.\nThe first bad commit could be any of:")
        for c in topo_order(repo, candidates)[::-1]:
            out(c)
        out("We cannot bisect more!")
        return "stuck"
    commit, weight = pick
    return _checkout_for_testing(repo, commit, len(candidates), weight)


def _checkout_for_testing(repo: Repository, sha: str, total: int, weight: int,
                          message: str | None = None) -> str:
    _switch_to(repo, sha, None)
    left = total - weight - 1
    out(message or f"Bisecting: {_plural(left, 'revision')} left to test after this "
                   f"(roughly {_plural(estimate_steps(total), 'step')})")
    out(f"[{sha}] {repo.read_commit(sha).subject}")
    return "testing"


# ----------------------------------------------------------------- commands
def _mark(repo: Repository, kind: str, revs: list[str]) -> None:
    if not revs:
        revs = ["HEAD"]
    for rev in revs:
        sha = repo.resolve_commit(rev)
        if kind == "bad":
            repo.update_ref("refs/bisect/bad", sha)
        else:
            repo.update_ref(f"refs/bisect/{kind}-{sha}", sha)
        _log(repo, f"# {kind}: [{sha}] {repo.read_commit(sha).subject}")
        _log(repo, f"hunt bisect {kind} {sha}")


def _start(repo: Repository, revs: list[str]) -> str:
    if not repo.head_sha():
        raise GitError("cannot bisect: there are no commits yet")
    first_time = not _active(repo)
    if first_time:
        branch = repo.current_branch()
        with open(_path(repo, START), "w", newline="\n") as f:
            f.write((branch or repo.head_sha()) + "\n")
    else:
        _clear_refs(repo)                                      # `start` again: begin a fresh search
    with open(_path(repo, LOG), "w", newline="\n") as f:
        f.write("")
    _log(repo, "hunt bisect start" + "".join(f" {r}" for r in revs))
    if revs:
        _mark(repo, "bad", revs[:1])
        if len(revs) > 1:
            _mark(repo, "good", revs[1:])
    return step(repo)


def _need_started(repo: Repository) -> None:
    if not _active(repo):
        raise GitError('You need to start by "hunt bisect start"')


def _reset(repo: Repository, target: str | None) -> int:
    if not _active(repo):
        err("We are not bisecting.")
        return 0
    with open(_path(repo, START)) as f:
        start = f.read().strip()
    where = target or start
    branch_sha = repo.read_ref(f"refs/heads/{where}")
    _clear_refs(repo)
    if branch_sha:
        _switch_to(repo, branch_sha, where)
        err(f"Switched to branch '{where}'")
    else:
        sha = repo.resolve_commit(where)
        _switch_to(repo, sha, None)
        err(f"HEAD is now at {short(sha)} {repo.read_commit(sha).subject}")
    for name in (START, LOG):
        try:
            os.unlink(_path(repo, name))
        except FileNotFoundError:
            pass
    return 0


def _run(repo: Repository, command: list[str]) -> int:
    _need_started(repo)
    if not command:
        raise GitError("bisect run: which command should decide good or bad?")
    v = Verdicts(repo)
    if not v.bad or not v.good:
        raise GitError("You need to give me at least one good and one bad revision.\n"
                       "(You can use \"hunt bisect bad\" and \"hunt bisect good\" for that.)")
    while True:
        out(f"running {shlex.join(command)}")
        rc = subprocess.call(command[0] if len(command) == 1 else command, shell=len(command) == 1)
        if rc == 125:
            kind = "skip"
        elif rc == 0:
            kind = "good"
        elif 1 <= rc < 128:
            kind = "bad"
        else:
            raise GitError(f"bisect run failed: exit code {rc} from '{shlex.join(command)}' is < 0 or >= 128")
        _mark(repo, kind, [])
        status = step(repo)
        if status == "found":
            out("bisect found first bad commit")
            return 0
        if status == "stuck":
            return 2


def cmd_bisect(args) -> int:
    repo = open_repo()
    action, rest = args.action, list(args.rest)
    if action == "start":
        _start(repo, rest)
        return 0
    if action == "reset":
        return _reset(repo, rest[0] if rest else None)
    _need_started(repo)
    if action in ("good", "old", "bad", "new", "skip"):
        kind = {"old": "good", "new": "bad"}.get(action, action)
        _mark(repo, kind, rest)
        return 2 if step(repo) == "stuck" else 0        # git also exits 2 when it cannot narrow further
    if action == "run":
        return _run(repo, rest)
    if action == "log":
        with open(_path(repo, LOG)) as f:
            out(f.read(), end="")
        return 0
    raise GitError(f"unknown bisect command '{action}'")
