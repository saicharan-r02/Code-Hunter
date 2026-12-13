"""``push``: send our new objects to a remote and move its refs (git-receive-pack)."""

from __future__ import annotations

import os

from . import config as cfgmod
from .commands import open_repo
from .errors import GitError
from .history import ancestors
from .pack import write_pack
from .remote import remote_names, remote_url
from .repo import Repository
from .trace import explain
from .transport import (AGENT, ZERO_SHA, RemoteInfo, demux_sideband, discover, open_url,
                        pkt_line, pkt_lines, split_credentials)
from .util import err


# ------------------------------------------------------- what to send
def _tree_objects(repo: Repository, tree_sha: str, into: set[str]) -> None:
    """Add a tree and everything under it (gitlinks excluded) to ``into``."""
    if tree_sha in into:
        return
    into.add(tree_sha)
    for entry in repo.read_tree(tree_sha):
        if entry.is_tree:
            _tree_objects(repo, entry.sha, into)
        elif entry.mode != "160000":
            into.add(entry.sha)


def objects_to_send(repo: Repository, new_shas: list[str], remote_tips: list[str]) -> list[str]:
    """Every object reachable from ``new_shas`` that the remote can't already have.

    The remote has everything reachable from the tips it advertised.  We skip the commits
    reachable from those (that we also hold), and for the trees/blobs we exclude whatever
    the boundary commits - the known parents of our new commits - already contain.
    Over-sending a duplicate is harmless; *under*-sending would corrupt the remote, so
    the exclusion set is deliberately conservative.
    """
    known: set[str] = set()
    for tip in remote_tips:
        if repo.objects.exists(tip):
            try:
                known |= ancestors(repo, repo.peel(tip, "commit"))
            except GitError:
                pass                                   # tag on a non-commit: ignore

    send: list[str] = []
    seen: set[str] = set()
    new_commits: list[str] = []
    for sha in new_shas:
        kind = repo.objects.read(sha)[0]
        while kind == "tag":                           # annotated tag: ship the tag object(s)
            if sha not in seen:
                seen.add(sha)
                send.append(sha)
            from .objects import parse_tag
            sha = parse_tag(repo.objects.read(sha)[1])[0]
            kind = repo.objects.read(sha)[0]
        if kind != "commit":
            raise GitError(f"pushing a {kind} directly is not supported")
        stack = [sha]
        while stack:                                   # walk new history back to the known boundary
            c = stack.pop()
            if c in known or c in seen:
                continue
            seen.add(c)
            new_commits.append(c)
            stack.extend(repo.read_commit(c).parents)

    boundary = {p for c in new_commits for p in repo.read_commit(c).parents if p in known}
    already: set[str] = set()
    for b in boundary:
        _tree_objects(repo, repo.read_commit(b).tree, already)

    send.extend(new_commits)
    trees: set[str] = set()
    for c in new_commits:
        _tree_objects(repo, repo.read_commit(c).tree, trees)
    send.extend(sorted(trees - already))
    return send


# ------------------------------------------------------- the conversation
def _send_pack(info: RemoteInfo, commands: list[tuple[str, str, str]], pack: bytes | None):
    """POST ref-update commands (+ pack) and return {ref: error-or-None}."""
    wanted_caps = ["report-status", "side-band-64k", "delete-refs", "ofs-delta", f"agent={AGENT}"]
    caps = [c for c in wanted_caps if c.split("=")[0] in info.caps or c.startswith("agent")]
    if "report-status" not in info.caps:
        raise GitError("remote does not support report-status; refusing to push blind")
    sideband = "side-band-64k" in caps
    body = b""
    for i, (old, new, ref) in enumerate(commands):
        line = f"{old} {new} {ref}"
        body += pkt_line(line + ("\0" + " ".join(caps) if i == 0 else "") + "\n")
    body += b"0000"
    if pack is not None:
        body += pack

    with open_url(info.base_url + "/git-receive-pack", data=body, auth=info.auth, headers={
            "Content-Type": "application/x-git-receive-pack-request",
            "Accept": "application/x-git-receive-pack-result"}) as resp:
        response = resp.read()
    payload = demux_sideband(response) if sideband else response
    lines = [p.decode("utf-8", "replace").rstrip("\n") for p in pkt_lines(payload) if p]
    explain(f"POST {info.base_url}/git-receive-pack: {len(commands)} ref update(s), "
            f"{len(pack or b''):,}-byte pack; server replied {lines}")
    if not lines or not lines[0].startswith("unpack"):
        raise GitError("unexpected reply from remote: " + (lines[0] if lines else "(empty)"))
    if lines[0] != "unpack ok":
        raise GitError(f"remote failed to unpack our pack: {lines[0]}")
    results: dict[str, str | None] = {}
    for line in lines[1:]:
        status, _, rest = line.partition(" ")
        ref, _, reason = rest.partition(" ")
        results[ref] = None if status == "ok" else (reason or "rejected by remote")
    return results


# ------------------------------------------------------- the command
def _expand(repo: Repository, spec: str):
    """'[+]src[:dst]' -> (src ref or None for delete, dst ref, force)."""
    force = spec.startswith("+")
    spec = spec.lstrip("+")
    src, colon, dst = spec.partition(":")

    def full(name: str, prefer_tag: bool = False) -> str:
        if name.startswith("refs/"):
            return name
        return f"refs/tags/{name}" if prefer_tag else f"refs/heads/{name}"

    if colon and not src:                              # ':branch' deletes
        return None, full(dst), force
    if repo.read_ref(f"refs/heads/{src}") or src.startswith("refs/heads/"):
        src_ref = full(src)
    elif repo.read_ref(f"refs/tags/{src}") or src.startswith("refs/tags/"):
        src_ref = full(src, prefer_tag=True)
    elif repo.read_ref(src) and src.startswith("refs/"):
        src_ref = src
    else:
        raise GitError(f"src refspec '{src}' does not match any")
    dst_ref = full(dst, prefer_tag=src_ref.startswith("refs/tags/")) if dst else src_ref
    return src_ref, dst_ref, force


def cmd_push(args) -> int:
    repo = open_repo()
    branch = repo.current_branch()
    remote = args.remote or (branch and repo.config.get(f"branch.{branch}.remote")) or "origin"
    url = remote_url(repo, remote)

    specs = list(args.refspecs)
    if args.delete:
        specs = [":" + s for s in specs]
    if args.tags:
        specs += [f"{ref}:{ref}" for ref in sorted(repo.list_refs("refs/tags/"))]
    if not specs:
        if not branch:
            raise GitError("You are not currently on a branch; say which ref to push.")
        merge = repo.config.get(f"branch.{branch}.merge")
        specs = [f"refs/heads/{branch}:{merge or f'refs/heads/{branch}'}"]
        if not repo.config.get(f"branch.{branch}.remote") and not args.set_upstream \
                and remote not in remote_names(repo):
            raise GitError("No configured push destination.")

    info = discover(url, "git-receive-pack")
    remote_refs = dict(info.refs)
    shown_url = split_credentials(url)[0]

    plan: list[tuple[str, str, str, str | None, bool]] = []   # (old, new, dst, src, force)
    rejected: list[tuple[str, str]] = []
    for spec in specs:
        src_ref, dst, force = _expand(repo, spec)
        force = force or args.force
        old = remote_refs.get(dst, ZERO_SHA)
        new = repo.read_ref(src_ref) if src_ref else ZERO_SHA
        if src_ref and not new:
            raise GitError(f"src refspec '{src_ref}' does not match any")
        if old == new:
            continue
        if new != ZERO_SHA and old != ZERO_SHA and not force:
            if dst.startswith("refs/tags/"):
                rejected.append((dst, "already exists"))
                continue
            if not repo.objects.exists(old) or old not in ancestors(repo, repo.peel(new, "commit")):
                reason = "fetch first" if not repo.objects.exists(old) else "non-fast-forward"
                rejected.append((dst, reason))
                continue
        plan.append((old, new, dst, src_ref, force))

    results: dict[str, str | None] = {}
    if plan:
        updates = [p for p in plan if p[1] != ZERO_SHA]
        pack = None
        if updates:
            shas = objects_to_send(repo, [p[1] for p in updates], [s for _, s in info.refs])
            pack = write_pack([repo.objects.read(s) for s in shas])
            explain(f"packed {len(shas)} object(s) that the remote lacks into {len(pack):,} bytes")
        results = _send_pack(info, [(o, n, d) for o, n, d, _, _ in plan], pack)

    lines = []
    for old, new, dst, src_ref, force in plan:
        label = dst.split("/", 2)[-1]
        arrow = f"{(src_ref or '(delete)').split('/', 2)[-1]} -> {label}"
        problem = results.get(dst, "no status from remote")
        if problem:
            lines.append(f" ! [remote rejected] {arrow} ({problem})")
            rejected.append((dst, problem))
        elif new == ZERO_SHA:
            lines.append(f" - [deleted]         {label}")
        elif old == ZERO_SHA:
            lines.append(f" * [new {'tag' if dst.startswith('refs/tags/') else 'branch'}]      {arrow}")
        else:
            try:
                fast = old in ancestors(repo, repo.peel(new, "commit")) if repo.objects.exists(old) else False
            except GitError:
                fast = False                         # a tag that doesn't point at a commit
            lines.append(f" {' ' if fast else '+'} {old[:7]}{'..' if fast else '...'}{new[:7]}  {arrow}"
                         + ("" if fast else " (forced update)"))
        if not problem and remote in remote_names(repo) and dst.startswith("refs/heads/"):
            track = f"refs/remotes/{remote}/{dst[len('refs/heads/'):]}"
            if new == ZERO_SHA:
                if repo.read_ref(track):
                    repo.delete_ref(track)
            else:
                repo.update_ref(track, new)
    for dst, reason in rejected:
        if not any(dst == p[2] for p in plan):
            label = dst.split("/", 2)[-1]
            lines.append(f" ! [rejected]        {label} -> {label} ({reason})")

    if not plan and not rejected:
        err("Everything up-to-date")
    else:
        err(f"To {shown_url}")
        for line in lines:
            err(line)

    if args.set_upstream and branch and not rejected:
        dst = next((p[2] for p in plan if p[3] == f"refs/heads/{branch}"), f"refs/heads/{branch}")
        path = os.path.join(repo.git_dir, "config")
        cfgmod.set_value(path, f"branch.{branch}.remote", remote)
        cfgmod.set_value(path, f"branch.{branch}.merge", dst)
        err(f"branch '{branch}' set up to track '{remote}/{dst[len('refs/heads/'):]}'.")
    if rejected:
        err("error: failed to push some refs to '" + shown_url + "'")
        if any(r in ("non-fast-forward", "fetch first") for _, r in rejected):
            err("hint: Updates were rejected because the remote contains work that you do\n"
                "hint: not have locally. Integrate the remote changes (hunt pull) before pushing,\n"
                "hint: or use --force if you are sure.")
        return 1
    return 0
