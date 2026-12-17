"""The staging area: ``.hunt/index`` (format version 2, read also for 3).

Layout: ``DIRC`` + version + entry count, then one record per file sorted by
path, then optional extensions, then a SHA-1 of everything before it. Each
record is 62 fixed bytes (ten 32-bit stat fields, 20-byte object id, 16-bit
flags) + the path + 1-8 NUL bytes padding the record to a multiple of 8.
"""

from __future__ import annotations

import hashlib
import os
import stat
import struct
from dataclasses import dataclass, field

from .errors import GitError
from .trace import explain

_FIXED = struct.Struct(">10I20sH")  # 62 bytes
_MASK = 0xFFFFFFFF


@dataclass
class IndexEntry:
    path: str
    sha: str
    mode: int            # e.g. 0o100644
    size: int = 0
    ctime_s: int = 0
    ctime_ns: int = 0
    mtime_s: int = 0
    mtime_ns: int = 0
    dev: int = 0
    ino: int = 0
    uid: int = 0
    gid: int = 0
    stage: int = 0

    @property
    def mode_str(self) -> str:
        return format(self.mode, "o")

    @property
    def mtime_total_ns(self) -> int:
        return self.mtime_s * 1_000_000_000 + self.mtime_ns

    @classmethod
    def from_stat(cls, path: str, sha: str, mode: int, st: os.stat_result) -> "IndexEntry":
        return cls(
            path=path, sha=sha, mode=mode, size=st.st_size & _MASK,
            ctime_s=(st.st_ctime_ns // 1_000_000_000) & _MASK,
            ctime_ns=(st.st_ctime_ns % 1_000_000_000) & _MASK,
            mtime_s=(st.st_mtime_ns // 1_000_000_000) & _MASK,
            mtime_ns=(st.st_mtime_ns % 1_000_000_000) & _MASK,
            dev=st.st_dev & _MASK, ino=st.st_ino & _MASK,
            uid=st.st_uid & _MASK, gid=st.st_gid & _MASK,
        )


def mode_from_stat(st: os.stat_result) -> int:
    """The mode git would record for a working-tree file."""
    if stat.S_ISLNK(st.st_mode):
        return 0o120000
    return 0o100755 if st.st_mode & 0o100 else 0o100644


@dataclass
class Index:
    entries: dict[str, IndexEntry] = field(default_factory=dict)
    mtime_ns: int = 0  # mtime of the index file; used for the "racy git" check
    # Unresolved merge conflicts: path -> {1: base, 2: ours, 3: theirs} (any may be absent).
    # Kept apart from `entries` so every stage-0 code path keeps seeing a clean map.
    conflicts: dict[str, dict[int, IndexEntry]] = field(default_factory=dict)

    # ------------------------------------------------------------- reading
    @classmethod
    def read(cls, path: str) -> "Index":
        try:
            with open(path, "rb") as f:
                data = f.read()
            mtime_ns = os.stat(path).st_mtime_ns
        except FileNotFoundError:
            return cls()
        if len(data) < 32 or data[:4] != b"DIRC":
            raise GitError("index file is corrupt (bad signature)")
        if hashlib.sha1(data[:-20]).digest() != data[-20:]:
            raise GitError("index file is corrupt (checksum mismatch)")
        version, count = struct.unpack(">II", data[4:12])
        if version not in (2, 3):
            raise GitError(f"unsupported index version {version}")

        entries: dict[str, IndexEntry] = {}
        conflicts: dict[str, dict[int, IndexEntry]] = {}
        pos = 12
        for _ in range(count):
            (c_s, c_ns, m_s, m_ns, dev, ino, mode, uid, gid, size,
             sha, flags) = _FIXED.unpack_from(data, pos)
            fixed = _FIXED.size
            if version >= 3 and flags & 0x4000:  # extended flags
                fixed += 2
            name_len = flags & 0x0FFF
            name_start = pos + fixed
            if name_len == 0x0FFF:  # long name: scan for the terminator
                name_end = data.index(b"\0", name_start)
            else:
                name_end = name_start + name_len
            path_str = os.fsdecode(data[name_start:name_end])
            entry = IndexEntry(path_str, sha.hex(), mode, size, c_s, c_ns, m_s, m_ns,
                               dev, ino, uid, gid, stage=(flags >> 12) & 3)
            if entry.stage:
                conflicts.setdefault(path_str, {})[entry.stage] = entry
            else:
                entries[path_str] = entry
            pos += (fixed + (name_end - name_start) + 8) // 8 * 8
        # Anything between `pos` and the trailer is extensions (TREE, REUC, ...).
        # They are caches that git rebuilds, so dropping them is safe.
        return cls(entries, mtime_ns, conflicts)

    # ------------------------------------------------------------- writing
    def serialize(self) -> bytes:
        everything = list(self.entries.values())
        for stages in self.conflicts.values():
            everything.extend(stages.values())
        ordered = sorted(everything, key=lambda e: (os.fsencode(e.path), e.stage))
        parts = [b"DIRC", struct.pack(">II", 2, len(ordered))]
        for e in ordered:
            raw_path = os.fsencode(e.path)
            flags = min(len(raw_path), 0x0FFF) | (e.stage << 12)
            record = _FIXED.pack(e.ctime_s, e.ctime_ns, e.mtime_s, e.mtime_ns,
                                 e.dev, e.ino, e.mode, e.uid, e.gid, e.size,
                                 bytes.fromhex(e.sha), flags) + raw_path
            padding = (len(record) + 8) // 8 * 8 - len(record)
            parts.append(record + b"\0" * padding)
        body = b"".join(parts)
        return body + hashlib.sha1(body).digest()

    def write(self, path: str) -> None:
        lock = path + ".lock"
        with open(lock, "wb") as f:
            f.write(self.serialize())
        os.replace(lock, path)
        self.mtime_ns = os.stat(path).st_mtime_ns
        explain(f"wrote the staging area ({os.path.basename(os.path.dirname(path))}/index) with {len(self.entries)} entries"
                + (f" and {len(self.conflicts)} unresolved conflict(s)" if self.conflicts else ""))

    # ------------------------------------------------------------ helpers
    def add(self, entry: IndexEntry) -> None:
        """Insert an entry, resolving file/directory conflicts like git does:
        adding 'a/b' evicts a file 'a'; adding file 'a' evicts everything in 'a/'."""
        parts = entry.path.split("/")
        for i in range(1, len(parts)):
            self.entries.pop("/".join(parts[:i]), None)
        prefix = entry.path + "/"
        for p in [p for p in self.entries if p.startswith(prefix)]:
            del self.entries[p]
        self.conflicts.pop(entry.path, None)     # staging a file resolves its conflict
        self.entries[entry.path] = entry

    def remove(self, path: str) -> None:
        """Forget a path entirely (stage 0 and any conflict stages)."""
        self.entries.pop(path, None)
        self.conflicts.pop(path, None)

    def flat(self) -> dict[str, tuple[str, str]]:
        """path -> (mode string, sha), the same shape a flattened tree has."""
        return {p: (e.mode_str, e.sha) for p, e in self.entries.items()}

    def tracked_dirs(self) -> set[str]:
        dirs: set[str] = set()
        for p in list(self.entries) + list(self.conflicts):
            parts = p.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                dirs.add("/".join(parts[:i]))
        return dirs
