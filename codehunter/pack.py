
from __future__ import annotations

import hashlib
import mmap
import struct
import zlib
from typing import TYPE_CHECKING

from .errors import GitError

if TYPE_CHECKING:
    from .objects import ObjectStore

COMMIT, TREE, BLOB, TAG = 1, 2, 3, 4
OFS_DELTA, REF_DELTA = 6, 7
TYPE_NAMES = {COMMIT: "commit", TREE: "tree", BLOB: "blob", TAG: "tag"}

_CHUNK = 16384




def inflate_at(buf, pos: int, expected_size: int) -> tuple[bytes, int]:
    d = zlib.decompressobj()
    parts = []
    cur = pos
    while not d.eof:
        chunk = buf[cur:cur + _CHUNK]
        if not chunk:
            raise GitError("truncated packfile (unterminated zlib stream)")
        parts.append(d.decompress(chunk))
        cur += len(chunk)
    end = cur - len(d.unused_data)
    data = b"".join(parts)
    if len(data) != expected_size:
        raise GitError("corrupt packfile: object size mismatch")
    return data, end


def parse_entry(buf, pos: int):
    start = pos
    try:
        c = buf[pos]
        pos += 1
        kind = (c >> 4) & 7
        size = c & 0x0F
        shift = 4
        while c & 0x80:
            c = buf[pos]
            pos += 1
            size |= (c & 0x7F) << shift
            shift += 7

        base = None
        if kind == OFS_DELTA:
            c = buf[pos]
            pos += 1
            offset = c & 0x7F
            while c & 0x80:
                c = buf[pos]
                pos += 1
                offset = ((offset + 1) << 7) | (c & 0x7F)
            base = ("ofs", start - offset)
        elif kind == REF_DELTA:
            base = ("ref", bytes(buf[pos:pos + 20]).hex())
            pos += 20
        elif kind not in TYPE_NAMES:
            raise GitError(f"corrupt packfile: unknown object type {kind}")
    except IndexError:
        raise GitError("truncated packfile") from None

    data, end = inflate_at(buf, pos, size)
    return kind, base, data, end


def _delta_varint(delta: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        c = delta[pos]
        pos += 1
        result |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return result, pos


def apply_delta(base: bytes, delta: bytes) -> bytes:
    try:
        base_size, pos = _delta_varint(delta, 0)
        result_size, pos = _delta_varint(delta, pos)
        if base_size != len(base):
            raise GitError("corrupt delta: base size mismatch")
        out = bytearray()
        n = len(delta)
        while pos < n:
            op = delta[pos]
            pos += 1
            if op & 0x80:
                offset = size = 0
                for i in range(4):
                    if op & (1 << i):
                        offset |= delta[pos] << (8 * i)
                        pos += 1
                for i in range(3):
                    if op & (0x10 << i):
                        size |= delta[pos] << (8 * i)
                        pos += 1
                if size == 0:
                    size = 0x10000
                if offset + size > len(base):
                    raise GitError("corrupt delta: copy out of range")
                out += base[offset:offset + size]
            elif op:
                out += delta[pos:pos + op]
                pos += op
            else:
                raise GitError("corrupt delta: reserved opcode 0")
    except IndexError:
        raise GitError("corrupt delta: truncated instruction") from None
    if len(out) != result_size:
        raise GitError("corrupt delta: result size mismatch")
    return bytes(out)




class PackFile:
    def __init__(self, idx_path: str):
        self.idx_path = idx_path
        self.pack_path = idx_path[:-4] + ".pack"
        with open(idx_path, "rb") as f:
            self.idx = f.read()
        if self.idx[:8] != b"\xfftOc\x00\x00\x00\x02":
            raise GitError(f"unsupported pack index format: {idx_path}")
        self.fanout = struct.unpack(">256I", self.idx[8:8 + 1024])
        self.count = self.fanout[255]
        self._sha_base = 8 + 1024
        self._crc_base = self._sha_base + 20 * self.count
        self._off_base = self._crc_base + 4 * self.count
        self._big_base = self._off_base + 4 * self.count
        self._pack = None

    def _buf(self):
        if self._pack is None:
            with open(self.pack_path, "rb") as f:
                self._pack = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        return self._pack

    def _sha_at(self, i: int) -> bytes:
        s = self._sha_base + 20 * i
        return self.idx[s:s + 20]

    def _find(self, sha: bytes) -> int | None:
        first = sha[0]
        lo = self.fanout[first - 1] if first else 0
        hi = self.fanout[first]
        while lo < hi:
            mid = (lo + hi) // 2
            cur = self._sha_at(mid)
            if cur < sha:
                lo = mid + 1
            elif cur > sha:
                hi = mid
            else:
                return mid
        return None

    def offset_of(self, sha: str) -> int | None:
        i = self._find(bytes.fromhex(sha))
        if i is None:
            return None
        (off,) = struct.unpack(">I", self.idx[self._off_base + 4 * i:self._off_base + 4 * i + 4])
        if off & 0x80000000:
            j = off & 0x7FFFFFFF
            (off,) = struct.unpack(">Q", self.idx[self._big_base + 8 * j:self._big_base + 8 * j + 8])
        return off

    def contains(self, sha: str) -> bool:
        return self._find(bytes.fromhex(sha)) is not None

    def all_shas(self) -> list[str]:
        return [self._sha_at(i).hex() for i in range(self.count)]

    def with_prefix(self, prefix: str) -> list[str]:
        return [s for s in self.all_shas() if s.startswith(prefix)]

    def read(self, sha: str, store: "ObjectStore") -> tuple[str, bytes]:
        offset = self.offset_of(sha)
        if offset is None:
            raise GitError(f"object {sha} not in pack")
        return self.read_at(offset, store)

    def read_at(self, offset: int, store: "ObjectStore") -> tuple[str, bytes]:
        buf = self._buf()
        deltas = []
        while True:
            kind, base, data, _ = parse_entry(buf, offset)
            if base is None:
                name, result = TYPE_NAMES[kind], data
                break
            deltas.append(data)
            if base[0] == "ofs":
                offset = base[1]
            else:  # REF_DELTA bases may be outside this pack.
                name, result = store.read(base[1])
                break
        for delta in reversed(deltas):
            result = apply_delta(result, delta)
        return name, result




def unpack_objects(pack: bytes, store: "ObjectStore") -> int:
    if len(pack) < 32 or pack[:4] != b"PACK":
        raise GitError("invalid packfile: bad signature")
    version, count = struct.unpack(">II", pack[4:12])
    if version not in (2, 3):
        raise GitError(f"unsupported pack version {version}")
    if hashlib.sha1(pack[:-20]).digest() != pack[-20:]:
        raise GitError("packfile checksum mismatch")

    entries: dict[int, tuple] = {}
    order: list[int] = []
    pos = 12
    for _ in range(count):
        offset = pos
        kind, base, data, pos = parse_entry(pack, pos)
        entries[offset] = (kind, base, data)
        order.append(offset)
    if pos != len(pack) - 20:
        raise GitError("packfile has trailing garbage")

    resolved: dict[int, tuple[str, bytes]] = {}
    by_sha: dict[str, tuple[str, bytes]] = {}

    def finish(offset: int, name: str, content: bytes) -> None:
        resolved[offset] = (name, content)
        by_sha[store.write(name, content)] = (name, content)

    pending = []
    for offset in order:
        kind, base, data = entries[offset]
        if base is None:
            finish(offset, TYPE_NAMES[kind], data)
        else:
            pending.append(offset)

    # REF_DELTA bases can follow their dependents or come from a thin pack's repository.
    while pending:
        still = []
        for offset in pending:
            _, base, delta = entries[offset]
            if base[0] == "ofs":
                found = resolved.get(base[1])
            else:
                found = by_sha.get(base[1])
                if found is None and store.exists(base[1]):
                    found = store.read(base[1])
            if found is None:
                still.append(offset)
                continue
            finish(offset, found[0], apply_delta(found[1], delta))
        if len(still) == len(pending):
            raise GitError("packfile has deltas with unresolvable bases")
        pending = still

    return count


_PACK_TYPE_CODES = {"commit": 1, "tree": 2, "blob": 3, "tag": 4}


def write_pack(objects: "list[tuple[str, bytes]]") -> bytes:
    out = bytearray(b"PACK" + struct.pack(">II", 2, len(objects)))
    for kind, data in objects:
        size = len(data)
        byte = (_PACK_TYPE_CODES[kind] << 4) | (size & 0x0F)
        size >>= 4
        while size:
            out.append(byte | 0x80)
            byte = size & 0x7F
            size >>= 7
        out.append(byte)
        out += zlib.compress(data)
    out += hashlib.sha1(out).digest()
    return bytes(out)
