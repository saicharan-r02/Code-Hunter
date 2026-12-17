"""The CodeCrafters stages (init .. commit-tree), cross-checked against git."""

import os
import unittest

from helpers import GitTestCase


class InitTests(GitTestCase):
    def setUp(self):
        super().setUp()
        self.env["CODEHUNTER_REPO_DIR"] = ".git"        # these tests compare with real git, which looks in .git

    def test_init_creates_a_repository_git_accepts(self):
        self.work = self.new_dir()
        proc = self.pg("init")
        self.assertEqual(proc.stdout.decode().strip(), "Initialized git directory")
        for part in ("objects", "refs", "HEAD"):
            self.assertTrue(os.path.exists(os.path.join(self.work, ".git", part)))
        self.assertEqual(self.slurp(os.path.join(self.work, ".git", "HEAD")), "ref: refs/heads/main\n")
        self.assertEqual(self.git_out("rev-parse", "--git-dir").strip(), ".git")
        self.assertEqual(self.git_out("status", "--short"), "")

    def test_init_in_new_directory_argument(self):
        self.work = self.new_dir()
        self.pg("init", "sub/dir")
        self.assertTrue(os.path.isdir(os.path.join(self.work, "sub", "dir", ".git", "objects")))

    def test_reinit_keeps_existing_data(self):
        self.work = self.pg_repo()
        self.write("a.txt", "x\n")
        sha = self.pg_out("hash-object", "-w", "a.txt").strip()
        self.pg("init")
        self.assertEqual(self.git_out("cat-file", "-p", sha), "x\n")


class BlobTests(GitTestCase):
    CONTENTS = {
        "empty": b"",
        "newline": b"hello world\n",
        "no_newline": b"no trailing newline",
        "binary": bytes(range(256)) * 40,
        "unicode": "héllo ✓ 日本語\n".encode(),
        "large": b"line of text\n" * 50_000,
    }

    def test_hash_object_matches_git(self):
        self.work = self.real_repo()
        for name, content in self.CONTENTS.items():
            with self.subTest(name):
                path = self.write(f"{name}.bin", content)
                self.assertEqual(self.pg_out("hash-object", path).strip(),
                                 self.git_out("hash-object", path).strip())

    def test_hash_object_w_writes_object_git_can_read(self):
        self.work = self.pg_repo()
        for name, content in self.CONTENTS.items():
            with self.subTest(name):
                path = self.write(f"{name}.bin", content)
                sha = self.pg_out("hash-object", "-w", path).strip()
                self.assertEqual(self.git("cat-file", "blob", sha).stdout, content)
        self.assertFsckClean()

    def test_hash_object_stdin(self):
        self.work = self.pg_repo()
        sha = self.pg_out("hash-object", "-w", "--stdin", input=b"from stdin\n").strip()
        self.assertEqual(self.git_out("cat-file", "-p", sha), "from stdin\n")

    def test_cat_file_reads_objects_written_by_git(self):
        self.work = self.real_repo()
        for name, content in self.CONTENTS.items():
            with self.subTest(name):
                path = self.write(f"{name}.bin", content)
                sha = self.git_out("hash-object", "-w", path).strip()
                # -p must emit the exact bytes: no trailing newline added
                self.assertEqual(self.pg("cat-file", "-p", sha).stdout, content)
                self.assertEqual(self.pg_out("cat-file", "-t", sha).strip(), "blob")
                self.assertEqual(self.pg_out("cat-file", "-s", sha).strip(), str(len(content)))

    def test_cat_file_accepts_abbreviated_ids_and_reports_missing(self):
        self.work = self.real_repo()
        path = self.write("a.txt", "abbrev\n")
        sha = self.git_out("hash-object", "-w", path).strip()
        self.assertEqual(self.pg_out("cat-file", "-p", sha[:8]), "abbrev\n")
        self.assertEqual(self.pg("cat-file", "-e", sha).returncode, 0)
        self.assertEqual(self.pg("cat-file", "-e", "0" * 40, check=False).returncode, 1)
        self.assertNotEqual(self.pg("cat-file", "-p", "f" * 40, check=False).returncode, 0)


class TreeTests(GitTestCase):
    def build_tree_fixture(self):
        self.write("test_file_1.txt", "hello world\n")
        self.write("test_dir_1/test_file_2.txt", "hello world\n")
        self.write("test_dir_2/test_file_3.txt", "hello world\n")
        # Sorting trap: git orders directories as 'name/', so 'foo.txt' < 'foo' < 'foo0'
        self.write("foo.txt", "dot\n")
        self.write("foo/inner.txt", "dir\n")
        self.write("foo0", "zero\n")
        self.write("foo-bar", "dash\n")
        self.write("run.sh", "#!/bin/sh\necho hi\n", mode=0o755)
        os.symlink("test_file_1.txt", os.path.join(self.work, "link"))
        self.write("nested/a/b/c/deep.txt", "deep\n")
        self.write("empty_dir_placeholder/.keep_not", "")  # non-empty dir on purpose

    def test_write_tree_matches_git(self):
        self.work = self.pg_repo()
        self.build_tree_fixture()
        os.makedirs(os.path.join(self.work, "really_empty"))   # git ignores empty dirs
        mine = self.pg_out("write-tree").strip()
        self.git("add", "-A")
        theirs = self.git_out("write-tree").strip()
        self.assertEqual(mine, theirs)
        self.assertFsckClean()

    def test_write_tree_empty_directory_is_the_empty_tree(self):
        self.work = self.pg_repo()
        self.assertEqual(self.pg_out("write-tree").strip(), "4b825dc642cb6eb9a060e54bf8d69288fbee4904")

    def test_ls_tree_matches_git(self):
        self.work = self.real_repo()
        self.build_tree_fixture()
        self.git("add", "-A")
        tree = self.git_out("write-tree").strip()
        self.assertSameOutput(["ls-tree", tree])
        self.assertSameOutput(["ls-tree", "--name-only", tree])
        self.assertSameOutput(["ls-tree", "-r", tree])
        self.assertSameOutput(["ls-tree", "-r", "--name-only", tree])

    def test_ls_tree_accepts_commit_and_pretty_cat_file_tree(self):
        self.work = self.real_repo()
        self.build_tree_fixture()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        self.assertSameOutput(["ls-tree", "HEAD"])
        tree = self.git_out("rev-parse", "HEAD^{tree}").strip()
        self.assertSameOutput(["cat-file", "-p", tree], ["ls-tree", tree])


class CommitTreeTests(GitTestCase):
    def test_commit_tree_matches_git_byte_for_byte(self):
        self.work = self.pg_repo()
        self.write("a.txt", "one\n")
        tree = self.pg_out("write-tree").strip()
        # same inputs + same fixed dates => the commit id must be identical
        mine = self.pg_out("commit-tree", tree, "-m", "Initial commit").strip()
        theirs = self.git_out("commit-tree", tree, "-m", "Initial commit").strip()
        self.assertEqual(mine, theirs)

        self.tick()
        mine2 = self.pg_out("commit-tree", tree, "-p", mine, "-m", "Second commit").strip()
        theirs2 = self.git_out("commit-tree", tree, "-p", mine, "-m", "Second commit").strip()
        self.assertEqual(mine2, theirs2)
        self.assertEqual(self.git_out("show", "--no-patch", "--format=%s|%P|%an|%ae", mine2).strip(),
                         f"Second commit|{mine}|Test Author|author@example.com")
        self.assertFsckClean()

    def test_commit_tree_multiple_parents_and_paragraphs(self):
        self.work = self.pg_repo()
        self.write("a.txt", "one\n")
        tree = self.pg_out("write-tree").strip()
        p1 = self.pg_out("commit-tree", tree, "-m", "p1").strip()
        self.tick()
        p2 = self.pg_out("commit-tree", tree, "-m", "p2").strip()
        args = (tree, "-p", p1, "-p", p2, "-m", "Merge subject", "-m", "Body paragraph")
        self.assertEqual(self.pg_out("commit-tree", *args).strip(),
                         self.git_out("commit-tree", *args).strip())

    def test_commit_tree_reads_message_from_stdin(self):
        self.work = self.pg_repo()
        self.write("a.txt", "one\n")
        tree = self.pg_out("write-tree").strip()
        mine = self.pg_out("commit-tree", tree, input=b"from stdin\n").strip()
        theirs = self.git_out("commit-tree", tree, input=b"from stdin\n").strip()
        self.assertEqual(mine, theirs)


if __name__ == "__main__":
    unittest.main()
