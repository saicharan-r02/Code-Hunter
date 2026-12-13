"""clone and packfile handling, verified against git's own http-backend."""

import filecmp
import os
import unittest

from gitserver import GitHTTPServer
from helpers import GitTestCase


class CloneFixture(GitTestCase):
    """A real-git repository with history deep enough to produce delta chains."""

    def make_source(self):
        src = self.real_repo("srcwork")
        self.work = src
        big = "".join(f"line {i}: the quick brown fox jumps over the lazy dog\n" for i in range(400))
        self.write("big.txt", big)
        self.write("bin.dat", bytes(range(256)) * 50)
        self.write("run.sh", "#!/bin/sh\necho hi\n", mode=0o755)
        self.write("deep/er/nest/file.txt", "nested\n")
        os.symlink("big.txt", os.path.join(src, "link"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "initial")
        for i in range(15):                                  # small edits => great delta bases
            self.tick()
            lines = big.splitlines(True)
            lines[i * 7] = f"edited in revision {i}\n"
            big = "".join(lines)
            self.write("big.txt", big)
            self.write(f"deep/er/nest/f{i}.txt", f"file {i}\n")
            self.git("add", "-A")
            self.git("commit", "-q", "-m", f"revision {i}")
        self.git("tag", "light")
        self.tick()
        self.git("tag", "-a", "annotated", "-m", "an annotated tag")
        self.git("checkout", "-q", "-b", "dev")
        self.write("dev.txt", "only on dev\n")
        self.git("add", "-A")
        self.tick()
        self.git("commit", "-q", "-m", "dev work")
        self.git("checkout", "-q", "main")
        # Serve a bare, aggressively repacked copy (that's what forces deltas).
        self.srv_root = self.new_dir("srv")
        bare = os.path.join(self.srv_root, "repo.git")
        self.git("clone", "-q", "--bare", src, bare, cwd=self.srv_root)
        self.git("repack", "-adf", "--depth=50", "--window=50", cwd=bare)
        self.bare = bare
        verify = self.git_out("verify-pack", "-v", *self._packs(bare))
        self.assertTrue(any(len(l.split()) >= 7 for l in verify.splitlines()),
                        "fixture should contain delta-compressed objects")

    @staticmethod
    def _packs(bare):
        d = os.path.join(bare, "objects", "pack")
        return [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".idx")]


class CloneTests(CloneFixture):
    def setUp(self):
        super().setUp()
        self.make_source()

    def test_clone_matches_the_source_repository(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            dest = os.path.join(self.tmp, "dest")
            self.pg("clone", f"{srv.url}/repo.git", dest, cwd=self.tmp)

            self.assertFsckClean(dest)                       # every object valid and reachable
            self.assertEqual(self.git_out("status", "--porcelain", cwd=dest), "")
            self.assertEqual(self.git_out("rev-parse", "HEAD", cwd=dest),
                             self.git_out("rev-parse", "main", cwd=self.bare))
            self.assertEqual(self.git_out("log", "--format=%H %s", cwd=dest),
                             self.git_out("log", "--format=%H %s", "main", cwd=self.bare))
            # all branches, as remote-tracking refs
            self.assertEqual(self.git_out("rev-parse", "origin/dev", cwd=dest),
                             self.git_out("rev-parse", "dev", cwd=self.bare))
            # tags, including the annotated tag *object* (not just its commit)
            for tag in ("light", "annotated"):
                self.assertEqual(self.git_out("rev-parse", f"refs/tags/{tag}", cwd=dest),
                                 self.git_out("rev-parse", f"refs/tags/{tag}", cwd=self.bare))
            self.assertEqual(self.git_out("cat-file", "-t", "annotated", cwd=dest).strip(), "tag")
            # working tree is byte-identical, modes and symlinks included
            cmp = filecmp.dircmp(self.work, dest, ignore=[".git"])
            self.assertEqual(cmp.diff_files + cmp.left_only + cmp.right_only, [])
            self.assertTrue(os.access(os.path.join(dest, "run.sh"), os.X_OK))
            self.assertEqual(os.readlink(os.path.join(dest, "link")), "big.txt")
            self.assertEqual(self.git_out("ls-files", "-s", cwd=dest),
                             self.git_out("ls-files", "-s", cwd=self.work))
            # config lets git know where we came from
            self.assertEqual(self.git_out("config", "remote.origin.url", cwd=dest).strip(),
                             f"{srv.url}/repo.git")
            self.assertIn("up to date with 'origin/main'", self.git_out("status", cwd=dest))

    def test_cloned_repo_is_fully_usable_by_codehunter(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            dest = os.path.join(self.tmp, "dest")
            self.pg("clone", f"{srv.url}/repo.git", dest, cwd=self.tmp)
            self.assertEqual(self.pg_out("status", "-s", cwd=dest), "")
            self.assertEqual(self.pg_out("fsck", cwd=dest, ), "")        # nothing dangling
            self.assertSameOutput(("log", "--oneline"), cwd=dest)
            self.pg("switch", "-c", "feature", cwd=dest)
            self.write("new.txt", "hello\n", cwd=dest)
            self.pg("add", "new.txt", cwd=dest)
            self.pg("commit", "-m", "from the clone", cwd=dest)
            self.assertFsckClean(dest)

    def test_default_directory_name_and_empty_destination(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            self.pg("clone", f"{srv.url}/repo.git", cwd=self.tmp)           # -> ./repo
            self.assertTrue(os.path.isdir(os.path.join(self.tmp, "repo", ".git")))
            os.makedirs(os.path.join(self.tmp, "empty"))
            self.pg("clone", f"{srv.url}/repo.git", "empty", cwd=self.tmp)  # empty dir is fine
            proc = self.pg("clone", f"{srv.url}/repo.git", "empty", cwd=self.tmp, check=False)
            self.assertNotEqual(proc.returncode, 0)                          # now it isn't

    def test_missing_repository_fails_cleanly(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            dest = os.path.join(self.tmp, "nope")
            proc = self.pg("clone", f"{srv.url}/does-not-exist.git", dest, cwd=self.tmp, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("fatal:", proc.stderr.decode())
            self.assertFalse(os.path.exists(dest), "failed clone must not leave a directory behind")

    def test_empty_remote_repository(self):
        empty = os.path.join(self.srv_root, "empty.git")
        self.git("init", "-q", "--bare", empty, cwd=self.srv_root)
        with GitHTTPServer(self.srv_root, self.env) as srv:
            dest = os.path.join(self.tmp, "e")
            proc = self.pg("clone", f"{srv.url}/empty.git", dest, cwd=self.tmp)
            self.assertIn("empty repository", proc.stderr.decode())
            self.assertTrue(os.path.isdir(os.path.join(dest, ".git")))

    def test_ls_remote_matches_git(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = sorted(self.pg_out("ls-remote", f"{srv.url}/repo.git").splitlines())
            theirs = sorted(self.git_out("ls-remote", f"{srv.url}/repo.git").splitlines())
            self.assertEqual([l for l in mine if "^{}" not in l],
                             [l for l in theirs if "^{}" not in l])


@unittest.skipUnless(os.environ.get("CODEHUNTER_NETWORK_TESTS"), "set CODEHUNTER_NETWORK_TESTS=1 to hit GitHub")
class LiveGitHubTest(GitTestCase):
    def test_clone_codecrafters_sample(self):
        dest = os.path.join(self.tmp, "sample")
        self.pg("clone", "https://github.com/codecrafters-io/git-sample-1", dest, cwd=self.tmp)
        self.assertFsckClean(dest)
        self.assertEqual(self.git_out("status", "--porcelain", cwd=dest), "")


if __name__ == "__main__":
    unittest.main()
