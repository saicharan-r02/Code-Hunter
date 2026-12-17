"""Git object model: hashing, loose-object storage, trees and commits.

Every git object is stored as ``<type> <size>\\0<payload>``; its id is the
SHA-1 of that whole byte string and, on disk, the bytes are zlib-compressed
into ``.hunt/objects/<first 2 hex>/<remaining 38 hex>``.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import zlib
from dataclasses import dataclass, field
from typing import Iterator

from .errors import GitError
from .trace import explain

OBJECT_KINDS = ("blob", "tree", "commit", "tag")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

_HEX = frozenset("0123456789abcdef")


def is_sha(text: str) -> bool:
    return len(text) == 40 and all(c in _HEX for c in text)


def object_header(kind: str, size: int) -> bytes:
    return f"{kind} {size}".encode() + b"\0"


def hash_bytes(kind: str, data: bytes) -> str:
    """SHA-1 of the object *including* its header (not just the payload)."""
    h = hashlib.sha1()
    h.update(object_header(kind, len(data)))
    h.update(data)
    return h.hexdigest()


# --------------------------------------------------------------------- store


class ObjectStore:
    """Reads loose objects and packfiles; writes loose objects."""

    def __init__(self, git_dir: str):
        self.git_dir = git_dir
        self.objects_dir = os.path.join(git_dir, "objects")
        self._packs: list | None = None

    # -- paths
    def loose_path(self, sha: str) -> str:
        return os.path.join(self.objects_dir, sha[:2], sha[2:])

    # -- packs (loaded lazily so plain loose-object use stays cheap)
    def packs(self) -> list:
        if self._packs is None:
            from .pack import PackFile

            self._packs = []
            pack_dir = os.path.join(self.objects_dir, "pack")
            if os.path.isdir(pack_dir):
                for name in sorted(os.listdir(pack_dir)):
                    if name.endswith(".idx") and os.path.exists(
                            os.path.join(pack_dir, name[:-4] + ".pack")):
                        self._packs.append(PackFile(os.path.join(pack_dir, name)))
        return self._packs

    def refresh(self) -> None:
        self._packs = None

    # -- writing
    def write(self, kind: str, data: bytes) -> str:
        if kind not in OBJECT_KINDS:
            raise GitError(f"invalid object type '{kind}'")
        sha = hash_bytes(kind, data)
        path = self.loose_path(sha)
        if os.path.exists(path):
            explain(f"{kind} {sha[:7]} already exists in {os.path.basename(self.git_dir)}/objects - nothing to write")
            return sha
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        # git's default loose-object compression is zlib level 1 (best speed)
        payload = zlib.compress(object_header(kind, len(data)) + data, 1)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix="tmp_obj_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            os.chmod(tmp, 0o444)  # git keeps objects read-only
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        explain(f"stored {kind} ({len(data)} bytes): sha1('{kind} {len(data)}\\0' + content) = {sha[:7]}.. "
                f"-> zlib -> {os.path.basename(self.git_dir)}/objects/{sha[:2]}/{sha[2:]}")
        return sha

    # -- reading
    def read(self, sha: str) -> tuple[str, bytes]:
        try:
            with open(self.loose_path(sha), "rb") as f:
                raw = zlib.decompress(f.read())
        except FileNotFoundError:
            for pack in self.packs():
                if pack.contains(sha):
                    return pack.read(sha, self)
            raise GitError(f"object {sha} not found") from None
        except zlib.error as e:
            raise GitError(f"corrupt loose object {sha}: {e}") from None
        nul = raw.find(b"\0")
        if nul < 0:
            raise GitError(f"corrupt object {sha}: missing header")
        try:
            kind, size = raw[:nul].decode().split(" ")
            size = int(size)
        except ValueError:
            raise GitError(f"corrupt object {sha}: bad header") from None
        data = raw[nul + 1:]
        if size != len(data):
            raise GitError(f"corrupt object {sha}: size mismatch")
        return kind, data

    def exists(self, sha: str) -> bool:
        if os.path.exists(self.loose_path(sha)):
            return True
        return any(p.contains(sha) for p in self.packs())

    # -- enumeration and abbreviation
    def iter_shas(self) -> Iterator[str]:
        seen = set()
        if os.path.isdir(self.objects_dir):
            for d in sorted(os.listdir(self.objects_dir)):
                if len(d) == 2 and all(c in _HEX for c in d):
                    for f in sorted(os.listdir(os.path.join(self.objects_dir, d))):
                        sha = d + f
                        if is_sha(sha):
                            seen.add(sha)
                            yield sha
        for pack in self.packs():
            for sha in pack.all_shas():
                if sha not in seen:
                    seen.add(sha)
                    yield sha

    def expand(self, prefix: str) -> str:
        """Expand an abbreviated object id; error if unknown or ambiguous."""
        prefix = prefix.lower()
        if len(prefix) < 4 or not all(c in _HEX for c in prefix):
            raise GitError(f"invalid object name '{prefix}'")
        if len(prefix) == 40:
            return prefix
        matches = set()
        d = os.path.join(self.objects_dir, prefix[:2])
        if os.path.isdir(d):
            for f in os.listdir(d):
                if (prefix[:2] + f).startswith(prefix):
                    matches.add(prefix[:2] + f)
        for pack in self.packs():
            matches.update(pack.with_prefix(prefix))
        if not matches:
            raise GitError(f"unknown object '{prefix}'")
        if len(matches) > 1:
            raise GitError(f"short object ID {prefix} is ambiguous")
        return matches.pop()


# --------------------------------------------------------------------- trees


@dataclass(frozen=True)
class TreeEntry:
    mode: str   # '100644', '100755', '120000', '160000', or '40000' (a tree)
    name: str
    sha: str

    @property
    def is_tree(self) -> bool:
        return self.mode == "40000"

    @property
    def kind(self) -> str:
        if self.mode == "40000":
            return "tree"
        if self.mode == "160000":
            return "commit"
        return "blob"


def tree_sort_key(entry: TreeEntry) -> bytes:
    """Git sorts tree entries bytewise, comparing directories as 'name/'.

    This is why ``foo.txt`` sorts *before* directory ``foo`` ('.' < '/').
    """
    return os.fsencode(entry.name) + (b"/" if entry.is_tree else b"")


def parse_tree(data: bytes) -> list[TreeEntry]:
    entries = []
    pos, n = 0, len(data)
    while pos < n:
        space = data.find(b" ", pos)
        nul = data.find(b"\0", space + 1)
        if space < 0 or nul < 0 or nul + 21 > n:
            raise GitError("corrupt tree object")
        mode = data[pos:space].decode()
        name = os.fsdecode(data[space + 1:nul])
        sha = data[nul + 1:nul + 21].hex()  # raw 20 bytes, not hex text
        entries.append(TreeEntry(mode, name, sha))
        pos = nul + 21
    return entries


def serialize_tree(entries: list[TreeEntry]) -> bytes:
    parts = []
    for e in sorted(entries, key=tree_sort_key):
        mode = format(int(e.mode, 8), "o")  # '040000' -> '40000'
        parts.append(mode.encode() + b" " + os.fsencode(e.name) + b"\0"
                     + bytes.fromhex(e.sha))
    return b"".join(parts)


def format_tree_entry(e: TreeEntry) -> str:
    """`git ls-tree` style line: '040000 tree <sha>\\t<name>'."""
    return f"{int(e.mode, 8):06o} {e.kind} {e.sha}\t{e.name}"


# ------------------------------------------------------------------- commits


@dataclass
class Commit:
    tree: str
    parents: list[str] = field(default_factory=list)
    author: str = ""
    committer: str = ""
    message: str = ""

    @property
    def subject(self) -> str:
        return self.message.strip("\n").split("\n", 1)[0]


def parse_commit(data: bytes) -> Commit:
    header, _, body = data.partition(b"\n\n")
    commit = Commit(tree="")
    for line in header.decode("utf-8", "surrogateescape").split("\n"):
        if line.startswith(" "):      # continuation line (e.g. gpgsig)
            continue
        key, _, value = line.partition(" ")
        if key == "tree":
            commit.tree = value
        elif key == "parent":
            commit.parents.append(value)
        elif key == "author":
            commit.author = value
        elif key == "committer":
            commit.committer = value
    if not commit.tree:
        raise GitError("corrupt commit object: no tree")
    commit.message = body.decode("utf-8", "surrogateescape")
    return commit


def serialize_commit(commit: Commit) -> bytes:
    lines = [f"tree {commit.tree}"]
    lines += [f"parent {p}" for p in commit.parents]
    lines += [f"author {commit.author}", f"committer {commit.committer}", ""]
    message = commit.message
    if not message.endswith("\n"):
        message += "\n"
    return ("\n".join(lines) + "\n" + message).encode("utf-8", "surrogateescape")


def split_ident(ident: str) -> tuple[str, str, int, str]:
    """'Name <email> 1234567890 +0000' -> (name, email, timestamp, tz)."""
    lt, gt = ident.rfind("<"), ident.rfind(">")
    if lt < 0 or gt < lt:
        return ident, "", 0, "+0000"
    rest = ident[gt + 1:].split()
    try:
        ts = int(rest[0])
    except (IndexError, ValueError):
        ts = 0
    tz = rest[1] if len(rest) > 1 else "+0000"
    return ident[:lt].strip(), ident[lt + 1:gt], ts, tz


def parse_tag(data: bytes) -> tuple[str, str]:
    """Return (target sha, target type) of an annotated tag object."""
    target = kind = ""
    for line in data.split(b"\n\n", 1)[0].decode("utf-8", "replace").split("\n"):
        key, _, value = line.partition(" ")
        if key == "object":
            target = value
        elif key == "type":
            kind = value
    return target, kind
