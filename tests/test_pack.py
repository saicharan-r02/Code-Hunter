"""Packfile parsing: both delta encodings, and what happens when the data is bad."""

import subprocess
import unittest

from helpers import GitTestCase
from codehunter.errors import GitError
from codehunter.pack import unpack_objects
from codehunter.repo import Repository


class PackTests(GitTestCase):
    def build_pack(self, offset_deltas: bool) -> bytes:
        self.work = self.real_repo("src")
        text = "".join(f"row {i} of a moderately long line of text to compress well\n" for i in range(300))
        for i in range(12):
            self.tick()
            rows = text.splitlines(True)
            rows[i * 11] = f"changed {i}\n"
            text = "".join(rows)
            self.write("data.txt", text)
            self.write(f"f{i}.txt", f"small {i}\n")
            self.git("add", "-A")
            self.git("commit", "-q", "-m", f"c{i}")
        objects = self.git_out("rev-list", "--objects", "--all")
        flag = "--delta-base-offset" if offset_deltas else "--no-delta-base-offset"
        proc = subprocess.run(["git", "pack-objects", "--stdout", "--window=50", "--depth=50", flag],
                              cwd=self.work, env=self.env, input=objects.encode(), capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def unpack_and_check(self, pack: bytes):
        dest = self.new_dir("dest")
        repo, _ = Repository.init(dest)
        count = unpack_objects(pack, repo.objects)
        self.assertGreater(count, 30)
        # Point a branch at the tip so git can walk everything, then let git verify it all.
        tip = self.git_out("rev-parse", "HEAD", cwd=self.work).strip()
        self.git("update-ref", "refs/heads/main", tip, cwd=dest)
        self.git("fsck", "--full", "--strict", cwd=dest)
        self.assertEqual(self.git_out("log", "--format=%T %s", cwd=dest),
                         self.git_out("log", "--format=%T %s", cwd=self.work))

    def test_ofs_delta_pack(self):
        self.unpack_and_check(self.build_pack(offset_deltas=True))

    def test_ref_delta_pack(self):
        self.unpack_and_check(self.build_pack(offset_deltas=False))

    def test_corrupt_pack_is_rejected(self):
        pack = bytearray(self.build_pack(offset_deltas=True))
        repo, _ = Repository.init(self.new_dir("dest"))
        pack[len(pack) // 2] ^= 0xFF
        with self.assertRaises(GitError):
            unpack_objects(bytes(pack), repo.objects)

    def test_truncated_pack_is_rejected(self):
        pack = self.build_pack(offset_deltas=True)
        repo, _ = Repository.init(self.new_dir("dest"))
        for cut in (5, 20, len(pack) // 2, len(pack) - 1):
            with self.assertRaises(GitError, msg=f"cut at {cut}"):
                unpack_objects(pack[:cut], repo.objects)

    def test_not_a_pack(self):
        repo, _ = Repository.init(self.new_dir("dest"))
        with self.assertRaises(GitError):
            unpack_objects(b"<html>502 Bad Gateway</html>", repo.objects)


if __name__ == "__main__":
    unittest.main()
