"""blame: which commit last touched each line of a file.

Method: start with every line of the file as of the chosen revision, "owned" by that commit.
For a commit C and its parent P, a line that also appears (unchanged) in P is not C's doing, so
it is handed down to P; a line that is not in P was introduced by C, and C is blamed.  Repeat
until every line is blamed.  Each line travels independently, so the order does not matter.

Merge commits hand a line to the first parent that has it; a line found in no parent was
written by the merge itself (a conflict resolution) and the merge is blamed.
"""

from __future__ import annotations

import difflib
from functools import lru_cache

from .commands import open_repo, rel_paths
from .diff import split_lines
from .errors import GitError
from .objects import split_ident
from .repo import Repository


class Blamer:
    """Blame one file; keeps caches so asking about many files in one repo stays fast."""

    def __init__(self, repo: Repository):
        self.repo = repo
        self._trees: dict[str, str] = {}

    def _blob_sha(self, commit_sha: str, path: str) -> str | None:
        tree = self.repo.read_commit(commit_sha).tree
        entry = None
        for part in path.split("/"):
            entry = next((e for e in self.repo.read_tree(tree) if e.name == part), None)
            if entry is None:
                return None
            tree = entry.sha
        return entry.sha if entry and not entry.is_tree and entry.mode != "160000" else None

    def lines_at(self, commit_sha: str, path: str) -> list[str] | None:
        sha = self._blob_sha(commit_sha, path)
        if sha is None:
            return None
        return split_lines(self.repo.objects.read(sha)[1].decode("utf-8", "surrogateescape"))

    @lru_cache(maxsize=4096)
    def _carry(self, commit_sha: str, parent_sha: str, path: str) -> dict[int, int] | None:
        """{line index in commit -> line index in parent} for lines the commit left alone."""
        mine, theirs = self.lines_at(commit_sha, path), self.lines_at(parent_sha, path)
        if mine is None or theirs is None:
            return None
        carried: dict[int, int] = {}
        for block in difflib.SequenceMatcher(None, theirs, mine, autojunk=False).get_matching_blocks():
            for k in range(block.size):
                carried[block.b + k] = block.a + k
        return carried

    def blame(self, rev_sha: str, path: str) -> list[tuple[str, int]]:
        """For each line of ``path`` at ``rev_sha``: (commit that wrote it, its line number there)."""
        start = self.lines_at(rev_sha, path)
        if start is None:
            raise GitError(f"no such path '{path}' in {rev_sha[:7]}")
        result: list[tuple[str, int] | None] = [None] * len(start)
        pending: dict[str, dict[int, int]] = {rev_sha: {i: i for i in range(len(start))}}
        while pending:
            commit_sha, wanted = pending.popitem()
            todo = dict(wanted)                         # final line -> line index in this commit
            for parent in self.repo.read_commit(commit_sha).parents:
                if not todo:
                    break
                carried = self._carry(commit_sha, parent, path)
                if carried is None:
                    continue
                handed = {final: carried[idx] for final, idx in todo.items() if idx in carried}
                if handed:
                    bucket = pending.setdefault(parent, {})
                    bucket.update(handed)
                    for final in handed:
                        del todo[final]
            for final, idx in todo.items():
                result[final] = (commit_sha, idx + 1)
        return result            # type: ignore[return-value]


def cmd_blame(args) -> int:
    from .util import out
    repo = open_repo()
    rev, path = args.rev, args.path
    if path is None:                                   # `blame file` (no revision)
        rev, path = None, rev
    if path is None:
        raise GitError("usage: hunt blame [<rev>] <file>")
    rel = rel_paths(repo, [path])[0]
    head = repo.resolve_commit(rev or "HEAD")
    lines = Blamer(repo).lines_at(head, rel)
    if lines is None:
        raise GitError(f"no such path {rel} in {rev or 'HEAD'}")
    owners = Blamer(repo).blame(head, rel)
    first, last = 1, len(lines)
    if args.lines:
        lo, _, hi = args.lines.partition(",")
        first, last = int(lo or 1), min(int(hi or len(lines)), len(lines))
    commits = {sha: repo.read_commit(sha) for sha, _ in owners}
    who = {sha: split_ident(c.author) for sha, c in commits.items()}
    name_width = max((len(who[owners[n - 1][0]][0]) for n in range(first, last + 1)), default=0)
    num_width = len(str(last))                      # git sizes the column to the last line shown
    for n in range(first, last + 1):
        sha, orig = owners[n - 1]
        name, _email, ts, tz = who[sha]
        stamp = format_date_iso(ts, tz)
        mark = "^" + sha[:7] if not commits[sha].parents else sha[:8]
        text = lines[n - 1].rstrip("\n")
        out(f"{mark} ({name:<{name_width}} {stamp} {n:>{num_width}}) {text}")
    return 0


def format_date_iso(ts: int, tz: str) -> str:
    from .pretty import _when
    return _when(ts, tz).strftime("%Y-%m-%d %H:%M:%S ") + tz
