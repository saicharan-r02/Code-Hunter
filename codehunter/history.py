
from __future__ import annotations

from collections import deque

from .repo import Repository


def ancestors(repo: Repository, sha: str) -> set[str]:
    seen = {sha}
    todo = deque([sha])
    while todo:
        for parent in repo.read_commit(todo.popleft()).parents:
            if parent not in seen:
                seen.add(parent)
                todo.append(parent)
    return seen


def is_ancestor(repo: Repository, maybe_ancestor: str, descendant: str) -> bool:
    return maybe_ancestor in ancestors(repo, descendant)


def merge_bases(repo: Repository, a: str, b: str) -> list[str]:
    from_a = ancestors(repo, a)
    common: list[str] = []
    seen = {b}
    todo = deque([b])
    while todo:
        sha = todo.popleft()
        if sha in from_a:
            common.append(sha)
            continue
        for parent in repo.read_commit(sha).parents:
            if parent not in seen:
                seen.add(parent)
                todo.append(parent)
    best = []
    for c in common:
        if not any(o != c and c in ancestors(repo, o) for o in common):
            best.append(c)
    return best


def ahead_behind(repo: Repository, local: str, upstream: str) -> tuple[int, int]:
    mine, theirs = ancestors(repo, local), ancestors(repo, upstream)
    return len(mine - theirs), len(theirs - mine)


def topo_order(repo: Repository, keep: set[str]) -> list[str]:
    import heapq
    commits = {c: repo.read_commit(c) for c in keep}
    kids: dict[str, list[str]] = {c: [] for c in keep}
    waiting = {}
    for c, obj in commits.items():
        inside = [p for p in obj.parents if p in keep]
        waiting[c] = len(inside)
        for p in inside:
            kids[p].append(c)

    def when(c: str):
        from .objects import split_ident
        return (split_ident(commits[c].committer)[2], c)

    heap = [when(c) for c, n in waiting.items() if n == 0]
    heapq.heapify(heap)
    ordered: list[str] = []
    while heap:
        _, c = heapq.heappop(heap)
        ordered.append(c)
        for k in kids[c]:
            waiting[k] -= 1
            if waiting[k] == 0:
                heapq.heappush(heap, when(k))
    return ordered


def commits_between(repo: Repository, exclude: str, include: str) -> list[str]:
    return topo_order(repo, ancestors(repo, include) - ancestors(repo, exclude))
