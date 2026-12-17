"""hunt's own Git hosting: the part of ``hunt serve`` that works like the Git side of GitHub.

    hunt serve                                   -> repositories live at http://localhost:8765/<owner>/<name>
    hunt remote add origin http://localhost:8765/Isai/demo
    hunt push -u origin main                     (the first push makes the repository)
    hunt clone http://localhost:8765/Isai/demo   hunt adopt http://localhost:8765/Isai/demo

It speaks Git's "smart HTTP" protocol, written from scratch here (no ``git`` program is run), so hunt can clone, fetch
and push to it, and real git can too (that is how the tests check it).

Each hosted repository is an ordinary hunt repository (a folder with a ``.hunt`` folder inside, and no files checked
out) under ``<hunt home>/hosted/<owner>/<name>``.

Rules the server keeps:
* names are letters, digits, ``.``, ``_`` and ``-`` only, so a name can never point outside the hosting folder;
* a push never rewrites history: updates that are not fast-forward are refused (CODEHUNTER_HOST_ALLOW_FORCE=1 allows
  them), and the branch HEAD points at cannot be deleted;
* a pushed branch must be a commit whose whole history arrived (a push with missing objects is refused);
* tags that exist are never moved.
"""

from __future__ import annotations

import gzip
import io
import os
import re
import shutil
import threading
import time
import zlib
from collections import deque

from .errors import GitError
from .history import ancestors
from .objects import parse_tag
from .pack import unpack_objects, write_pack
from .push import objects_to_send
from .repo import Repository, check_ref_name
from .transport import AGENT, ZERO_SHA, pkt_line

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
RESERVED = {"api", "webhook", "assets", "static", "con", "prn", "aux", "nul",
            *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
MAX_PUSH_BYTES = int(os.environ.get("CODEHUNTER_MAX_PUSH_MB", "200") or 200) * 1024 * 1024
PUSHES: deque = deque(maxlen=50)            # the newest pushes, for the dashboard
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


# ------------------------------------------------------------------ names and folders
def check_name(kind: str, value: str) -> str:
    if not NAME_RE.match(value) or value.lower() in RESERVED or value.endswith((".", ".lock")):
        raise GitError(f"'{value}' is not a valid {kind} name: use letters, digits, '.', '_' and '-' only "
                       f"(up to 64 characters, starting with a letter or digit)")
    return value


def clean_repo_name(name: str) -> str:
    """'demo.git' -> 'demo' (the .git ending is only how Git servers write an address)."""
    return name[:-4] if name.endswith(".git") and len(name) > 4 else name


def default_hosted_dir() -> str:
    explicit = os.environ.get("CODEHUNTER_HOSTED_DIR", "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    return os.path.join(os.path.expanduser(os.environ.get("CODEHUNTER_HOME", "~/.codehunter")), "hosted")


class HostedRepos:
    """The folder that holds every hosted repository."""

    def __init__(self, root: str | None = None):
        self.root = os.path.abspath(root or default_hosted_dir())

    def path(self, owner: str, name: str) -> str:
        return os.path.join(self.root, check_name("owner", owner), check_name("repository", clean_repo_name(name)))

    def exists(self, owner: str, name: str) -> bool:
        return os.path.isdir(os.path.join(self.path(owner, name), ".hunt")) or \
            os.path.isdir(os.path.join(self.path(owner, name), ".git"))

    def _twin(self, owner: str, name: str) -> str | None:
        """An existing owner/name that differs only in letters' case (file systems disagree about those)."""
        try:
            for o in os.listdir(self.root):
                if o.lower() == owner.lower():
                    for n in os.listdir(os.path.join(self.root, o)):
                        if n.lower() == name.lower() and (o, n) != (owner, name):
                            return f"{o}/{n}"
        except OSError:
            pass
        return None

    def open(self, owner: str, name: str) -> Repository:
        if not self.exists(owner, name):
            raise GitError(f"repository '{owner}/{clean_repo_name(name)}' not found")
        return Repository(self.path(owner, name))

    def create(self, owner: str, name: str) -> Repository:
        name = clean_repo_name(name)
        folder = self.path(owner, name)
        twin = self._twin(owner, name)
        if twin:
            raise GitError(f"'{twin}' already exists (names that differ only in capital letters count as the same)")
        os.makedirs(folder, exist_ok=True)
        repo, _ = Repository.init(folder, branch="main")
        return repo

    def delete(self, owner: str, name: str) -> None:
        folder = self.path(owner, name)
        if not self.exists(owner, name):
            raise GitError(f"repository '{owner}/{clean_repo_name(name)}' not found")
        shutil.rmtree(folder)
        parent = os.path.dirname(folder)
        if not os.listdir(parent):
            os.rmdir(parent)

    def names(self) -> list[tuple[str, str]]:
        found = []
        try:
            owners = sorted(os.listdir(self.root))
        except OSError:
            return []
        for owner in owners:
            base = os.path.join(self.root, owner)
            if not os.path.isdir(base) or not NAME_RE.match(owner):
                continue
            for name in sorted(os.listdir(base)):
                if NAME_RE.match(name) and self.exists(owner, name):
                    found.append((owner, name))
        return found

    def describe(self, owner: str, name: str) -> dict:
        repo = self.open(owner, name)
        branches = []
        for ref, sha in repo.list_refs("refs/heads/").items():
            try:
                c = repo.read_commit(sha)
                branches.append({"name": ref[len("refs/heads/"):], "sha": sha, "subject": c.subject,
                                 "author": c.author.split("<")[0].strip(), "time": _commit_time(c)})
            except GitError:
                branches.append({"name": ref[len("refs/heads/"):], "sha": sha, "subject": "", "author": "", "time": 0})
        head = repo.head_ref()
        return {"owner": owner, "name": name, "full_name": f"{owner}/{name}",
                "default_branch": head[len("refs/heads/"):] if head and head.startswith("refs/heads/") else None,
                "empty": not branches, "branches": sorted(branches, key=lambda b: -b["time"]),
                "tags": len(repo.list_refs("refs/tags/")), "updated": max([b["time"] for b in branches] or [0])}

    def lock(self, owner: str, name: str) -> threading.Lock:
        key = self.path(owner, name)
        with _locks_guard:
            return _locks.setdefault(key, threading.Lock())


def _commit_time(commit) -> int:
    try:
        return int(commit.author.rsplit(" ", 2)[-2])
    except (ValueError, IndexError):
        return 0


# ------------------------------------------------------------------ reading a request body
def read_request_body(rfile, headers, limit: int = MAX_PUSH_BYTES) -> bytes:
    """The body of a git request: plain, ``Transfer-Encoding: chunked`` (big pushes) and/or gzip (big fetch requests)."""
    if "chunked" in (headers.get("Transfer-Encoding") or "").lower():
        out = bytearray()
        while True:
            size_line = rfile.readline(1024).strip()
            try:
                size = int(size_line.split(b";")[0], 16)
            except ValueError:
                raise GitError("bad chunked request") from None
            if size == 0:
                while rfile.readline(1024).strip():          # trailers, up to the blank line
                    pass
                break
            out += rfile.read(size)
            rfile.readline(8)                                # the CRLF after each chunk
            if len(out) > limit:
                raise GitError("request too large")
        body = bytes(out)
    else:
        try:
            length = int(headers.get("Content-Length") or 0)
        except ValueError:
            raise GitError("bad Content-Length") from None
        if not 0 <= length <= limit:
            raise GitError("request too large")
        body = rfile.read(length)
    if (headers.get("Content-Encoding") or "").lower() == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as z:
                body = z.read(limit + 1)
        except (OSError, EOFError, zlib.error):
            raise GitError("bad gzip request") from None
        if len(body) > limit:
            raise GitError("request too large")
    return body


# ------------------------------------------------------------------ the protocol
def _sideband(data: bytes, size: int = 65515) -> bytes:
    out = bytearray()
    for i in range(0, len(data), size):
        out += pkt_line(b"\x01" + data[i:i + size])
    return bytes(out) + b"0000"


def advertise(repo: Repository, service: str) -> bytes:
    """The answer to ``GET info/refs?service=git-upload-pack`` (or git-receive-pack): refs and abilities."""
    if service not in ("git-upload-pack", "git-receive-pack"):
        raise GitError("unknown service")
    refs = {n: s for n, s in repo.list_refs("refs/").items() if n.startswith(("refs/heads/", "refs/tags/"))}
    head = repo.read_ref("HEAD")
    caps = ["side-band-64k", "ofs-delta", f"agent={AGENT}"]
    if service == "git-upload-pack":
        caps += ["no-progress", "object-format=sha1"]
        target = repo.head_ref()
        if target and head:
            caps.insert(0, f"symref=HEAD:{target}")
    else:
        caps += ["report-status", "delete-refs", "object-format=sha1"]
    shown = ([("HEAD", head)] if head and service == "git-upload-pack" else []) + sorted(refs.items())
    body = pkt_line(f"# service={service}\n") + b"0000"
    if not shown:
        body += pkt_line(f"{ZERO_SHA} capabilities^{{}}\0{' '.join(caps)}\n")
    for i, (name, sha) in enumerate(shown):
        body += pkt_line(f"{sha} {name}" + (f"\0{' '.join(caps)}" if i == 0 else "") + "\n")
    return body + b"0000"


def _pkts(body: bytes):
    """(payload or None for a flush, offset after it) for each packet at the start of ``body``."""
    pos = 0
    while pos + 4 <= len(body):
        try:
            length = int(body[pos:pos + 4], 16)
        except ValueError:
            raise GitError("malformed request") from None
        if length < 4:
            pos += 4
            yield None, pos
            continue
        if pos + length > len(body):
            raise GitError("truncated request")
        payload = body[pos + 4:pos + length]
        pos += length
        yield payload, pos


def upload_pack(repo: Repository, body: bytes) -> bytes:
    """Answer ``POST git-upload-pack``: what the client wants and already has -> a pack of the difference."""
    wants: list[str] = []
    haves: list[str] = []
    caps: set[str] = set()
    done = False
    for payload, _ in _pkts(body):
        if payload is None:
            continue
        line = payload.rstrip(b"\n").decode("utf-8", "replace")
        if line.startswith("want "):
            parts = line[5:].split(" ")
            wants.append(parts[0])
            caps |= set(parts[1:])
        elif line.startswith("have "):
            haves.append(line[5:].split(" ")[0])
        elif line == "done":
            done = True
        elif line.startswith(("shallow ", "deepen", "filter ")):
            return pkt_line("ERR shallow and partial clones are not supported by the hunt server\n")
    if not wants:
        return b"0000"
    if not all(SHA_RE.match(s) for s in wants + haves):
        return pkt_line("ERR bad object name\n")
    for sha in wants:
        if not repo.objects.exists(sha):
            return pkt_line(f"ERR upload-pack: not our ref {sha}\n")
    common = [h for h in haves if repo.objects.exists(h)]
    answer = pkt_line(f"ACK {common[0]}\n") if common else pkt_line("NAK\n")
    if not done:
        return answer                                       # a round of "what do we have in common?"
    try:
        shas = objects_to_send(repo, wants, common)
        pack = write_pack([repo.objects.read(s) for s in shas])
    except GitError as exc:
        return pkt_line(f"ERR {exc}\n")
    if "side-band-64k" in caps:
        return answer + _sideband(pack)
    if "side-band" in caps:
        return answer + _sideband(pack, 995)
    return answer + pack


def _is_connected(repo: Repository, tip: str, known: set[str]) -> str | None:
    """None when every object ``tip`` needs is present; otherwise the id of one that is missing."""
    if not repo.objects.exists(tip):
        return tip
    kind = repo.objects.read(tip)[0]
    while kind == "tag":
        tip = parse_tag(repo.objects.read(tip)[1])[0]
        if not repo.objects.exists(tip):
            return tip
        kind = repo.objects.read(tip)[0]
    if kind != "commit":
        return None
    seen_trees: set[str] = set()

    def check_tree(sha: str) -> str | None:
        if sha in seen_trees:
            return None
        seen_trees.add(sha)
        if not repo.objects.exists(sha):
            return sha
        for entry in repo.read_tree(sha):
            if entry.mode == "160000":
                continue
            if entry.is_tree:
                missing = check_tree(entry.sha)
                if missing:
                    return missing
            elif not repo.objects.exists(entry.sha):
                return entry.sha
        return None

    stack, seen = [tip], set()
    while stack:
        c = stack.pop()
        if c in known or c in seen:
            continue
        seen.add(c)
        if not repo.objects.exists(c):
            return c
        commit = repo.read_commit(c)
        missing = check_tree(commit.tree)
        if missing:
            return missing
        stack.extend(commit.parents)
    return None


def receive_pack(repo: Repository, body: bytes, who: str = "") -> tuple[bytes, list[dict]]:
    """Answer ``POST git-receive-pack``: store the pack, move the refs, say what happened for each ref.

    Returns (the response, the list of updates that were accepted)."""
    commands: list[tuple[str, str, str]] = []
    caps: set[str] = set()
    end = 0
    for payload, after in _pkts(body):
        end = after
        if payload is None:
            break
        line = payload.rstrip(b"\n")
        if b"\0" in line:
            line, _, c = line.partition(b"\0")
            caps = set(c.decode("utf-8", "replace").split())
        parts = line.decode("utf-8", "replace").split(" ", 2)
        if len(parts) != 3 or not SHA_RE.match(parts[0]) or not SHA_RE.match(parts[1]):
            raise GitError("malformed ref update")
        if parts[0].startswith(("shallow", "push-cert")):
            raise GitError("not supported")
        commands.append((parts[0], parts[1], parts[2]))
    pack = body[end:]
    lines: list[str] = []
    accepted: list[dict] = []

    unpack_error = None
    if any(new != ZERO_SHA for _, new, _ in commands) and pack:
        try:
            unpack_objects(pack, repo.objects)
        except (GitError, ValueError, zlib.error, IndexError, KeyError) as exc:
            unpack_error = str(exc) or "bad pack"
    lines.append("unpack ok" if unpack_error is None else f"unpack {unpack_error}")

    allow_force = os.environ.get("CODEHUNTER_HOST_ALLOW_FORCE", "").lower() in ("1", "true", "yes")
    head_target = repo.head_ref()
    # Everything the repository already holds is "known": a push only has to bring what is new.
    known: set[str] = set()
    for tip in repo.list_refs("refs/").values():
        try:
            known |= ancestors(repo, repo.peel(tip, "commit"))
        except GitError:
            pass
    for old, new, ref in commands:
        def refuse(reason: str, ref=ref):
            lines.append(f"ng {ref} {reason}")
        if unpack_error:
            refuse("unpacker error")
            continue
        try:
            check_ref_name(ref)
        except GitError:
            refuse("funny refname")
            continue
        if not ref.startswith(("refs/heads/", "refs/tags/")):
            refuse("only branches and tags can be pushed")
            continue
        current = repo.read_ref(ref)
        if (current or ZERO_SHA) != old:
            refuse("stale info: the branch moved, fetch first")
            continue
        if new == ZERO_SHA:                                            # delete
            if not current:
                refuse("does not exist")
            elif ref == head_target:
                refuse("refusing to delete the default branch")
            elif ref.startswith("refs/tags/"):
                refuse("tags are not deleted from the server")
            else:
                repo.delete_ref(ref)
                lines.append(f"ok {ref}")
                accepted.append({"ref": ref, "old": old, "new": new})
            continue
        missing = _is_connected(repo, new, known)
        if missing:
            refuse(f"missing object {missing[:10]} (the push did not bring the whole history)")
            continue
        kind = repo.objects.read(new)[0]
        if ref.startswith("refs/heads/") and kind != "commit":
            refuse("a branch must point at a commit")
            continue
        if current and ref.startswith("refs/tags/"):
            refuse("already exists (tags are not moved)")
            continue
        if current and ref.startswith("refs/heads/") and not allow_force:
            try:
                fast = current in ancestors(repo, repo.peel(new, "commit"))
            except GitError:
                fast = False
            if not fast:
                refuse("non-fast-forward: this server does not rewrite history")
                continue
        was_empty = not repo.list_refs("refs/heads/")
        repo.update_ref(ref, new, f"push{(' by ' + who) if who else ''}")
        if was_empty and ref.startswith("refs/heads/") and not repo.read_ref("HEAD"):
            repo.write_symbolic_ref("HEAD", ref)                       # the first branch becomes the default
        lines.append(f"ok {ref}")
        accepted.append({"ref": ref, "old": old, "new": new})

    report = b"".join(pkt_line(line + "\n") for line in lines) + b"0000"
    if "side-band-64k" in caps:
        return pkt_line(b"\x01" + report) + b"0000", accepted
    return report, accepted


def record_push(full_name: str, updates: list[dict], who: str = "") -> None:
    for u in updates:
        PUSHES.appendleft({"repo": full_name, "ref": u["ref"], "old": u["old"], "new": u["new"],
                           "at": time.time(), "by": who})


# ------------------------------------------------------------------ the `hunt host` command
def cmd_host(args) -> int:
    """``hunt host list | create owner/name | delete owner/name``: manage the repositories without a browser."""
    from .settings import Settings
    from .util import out
    hosted = HostedRepos(Settings.from_env().hosted_dir)
    base = f"http://localhost:{args.port}"

    def split(spec: str) -> tuple[str, str]:
        owner, slash, name = (spec or "").partition("/")
        if not slash or "/" in name:
            raise GitError("say which repository as owner/name, for example: Isai/demo")
        return owner, clean_repo_name(name)

    if args.action == "list":
        names = hosted.names()
        if not names:
            out(f"No repositories yet (they live in {hosted.root}).\n"
                f"Make one:  hunt host create Isai/demo      or just push to {base}/Isai/demo")
        for owner, name in names:
            info = hosted.describe(owner, name)
            tip = info["branches"][0] if info["branches"] else None
            out(f"{owner}/{name:<20} {base}/{owner}/{name}   "
                + (f"{len(info['branches'])} branch(es), latest: {tip['subject']}" if tip else "empty"))
        return 0
    owner, name = split(args.name)
    if args.action == "create":
        hosted.create(owner, name)
        out(f"Created {owner}/{name}  ->  {base}/{owner}/{name}")
        out("In the project folder:")
        out(f"  hunt remote add origin {base}/{owner}/{name}")
        out("  hunt push -u origin main")
        out("(`hunt serve` must be running.)")
        return 0
    if not args.yes:
        raise GitError(f"this deletes {owner}/{name} and all its history from the server. Run again with --yes to do it")
    hosted.delete(owner, name)
    out(f"Deleted {owner}/{name}")
    return 0
