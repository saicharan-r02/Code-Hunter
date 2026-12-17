"""Replays the CodeCrafters tester, stage by stage, exactly as the stage pages describe.

Each test mirrors the "Tests" section of one stage and drives the program through
``your_program.sh`` from an unrelated working directory - the way the real tester does.
"""

import os
import subprocess
import zlib

from gitserver import GitHTTPServer
from helpers import GitTestCase, ROOT, launcher

PROGRAM = os.path.join(ROOT, "your_program.sh")


class Tester(GitTestCase):
    def prog(self, *args, cwd=None, check=True):
        proc = subprocess.run([*launcher(PROGRAM), *args], cwd=cwd or self.work, env=self.env,
                              capture_output=True)
        if check and proc.returncode != 0:
            self.fail(f"your_program.sh {' '.join(args)} -> {proc.returncode}\n{proc.stderr.decode()}")
        return proc

    def fresh(self, name="test_dir"):
        self.work = self.new_dir(name)
        self.prog("init")
        return self.work


class Stage1_Init(Tester):
    def test_init(self):
        self.work = self.new_dir()
        self.assertEqual(self.prog("init").stdout, b"Initialized git directory\n")
        for p in (".git", ".git/objects", ".git/refs", ".git/HEAD"):
            self.assertTrue(os.path.exists(os.path.join(self.work, p)), p)
        self.assertEqual(self.slurp(os.path.join(self.work, ".git/HEAD")), "ref: refs/heads/main\n")


class Stage2_CatFile(Tester):
    def test_cat_file_prints_blob_without_trailing_newline(self):
        self.fresh()
        for content in ("hello world", "some random string 8f3a\n", "", "multi\nline\ntext"):
            self.write("test.txt", content)
            sha = self.git_out("hash-object", "-w", "test.txt").strip()
            out = self.prog("cat-file", "-p", sha).stdout
            self.assertEqual(out, content.encode(), f"content {content!r}")


class Stage3_HashObject(Tester):
    def test_hash_object_matches_gits_object_file_exactly(self):
        self.fresh()
        self.write("test.txt", "hello world\n")
        sha = self.prog("hash-object", "-w", "test.txt").stdout.decode().strip()
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        self.assertEqual(sha, "3b18e512dba79e4c8300dd08aeb37f8e728b8dad")       # value from the stage page
        ours = os.path.join(self.work, ".git/objects", sha[:2], sha[2:])
        # what official git would write, in a separate repo
        ref = self.real_repo("reference")
        self.write("test.txt", "hello world\n", cwd=ref)
        self.git("hash-object", "-w", "test.txt", cwd=ref)
        theirs = os.path.join(ref, ".git/objects", sha[:2], sha[2:])
        self.assertEqual(self.slurp(ours, "rb"), self.slurp(theirs, "rb"),
                         "loose object bytes differ from what git writes")
        self.assertEqual(zlib.decompress(self.slurp(ours, "rb")), b"blob 12\0hello world\n")


class Stage4_LsTree(Tester):
    def test_name_only_listing_from_the_stage_page(self):
        self.fresh()
        self.write("file1", "1\n")
        self.write("dir1/file_in_dir_1", "a\n")
        self.write("dir1/file_in_dir_2", "b\n")
        self.write("dir2/file_in_dir_3", "c\n")
        self.git("add", ".")
        tree = self.git_out("write-tree").strip()
        self.assertEqual(self.prog("ls-tree", "--name-only", tree).stdout.decode(),
                         "dir1\ndir2\nfile1\n")


class Stage5_WriteTree(Tester):
    def test_write_tree_of_the_working_directory_without_git_add(self):
        self.fresh()
        self.write("test_file_1.txt", "hello world\n")
        self.write("test_dir_1/test_file_2.txt", "hello world\n")
        self.write("test_dir_2/test_file_3.txt", "hello world\n")
        sha = self.prog("write-tree").stdout.decode().strip()
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        # what the official git would produce for this directory
        self.git("add", ".")
        self.assertEqual(sha, self.git_out("write-tree").strip())
        self.assertEqual(self.git_out("ls-tree", "-r", "--name-only", sha).split(),
                         ["test_dir_1/test_file_2.txt", "test_dir_2/test_file_3.txt", "test_file_1.txt"])
        self.assertFsckClean()

    def test_git_orders_a_directory_after_a_file_whose_name_extends_its_own(self):
        """'foo.txt' sorts before directory 'foo' because git compares the dir as 'foo/'."""
        self.fresh()
        self.write("foo/inner", "x\n")
        self.write("foo.txt", "y\n")
        self.write("foo-bar", "z\n")
        sha = self.prog("write-tree").stdout.decode().strip()
        self.git("add", ".")
        self.assertEqual(sha, self.git_out("write-tree").strip())


class Stage6_CommitTree(Tester):
    def test_commit_tree_with_parent_and_message(self):
        self.fresh()
        self.write("test.txt", "hello world\n")
        self.git("add", ".")
        tree = self.git_out("write-tree").strip()
        first = self.git_out("commit-tree", tree, "-m", "Initial commit").strip()
        sha = self.prog("commit-tree", tree, "-p", first, "-m", "Second commit").stdout.decode().strip()
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        shown = self.git_out("show", "--no-patch", "--format=%T|%P|%s", sha).strip()
        self.assertEqual(shown, f"{tree}|{first}|Second commit")
        self.assertFsckClean()


class Stage7_Clone(Tester):
    def test_clone_then_check_a_file_and_commit_attributes(self):
        src = self.real_repo("origin")
        self.write("README.md", "# sample\n", cwd=src)
        self.write("src/hello.txt", "hello from the sample repo\n", cwd=src)
        self.git("add", ".", cwd=src)
        self.git("commit", "-q", "-m", "Initial commit", cwd=src)
        self.write("src/hello.txt", "hello again\n", cwd=src)
        self.tick()
        self.git("commit", "-q", "-am", "Second commit", cwd=src)
        root = self.new_dir("srv")
        subprocess.run(["git", "clone", "-q", "--bare", src, os.path.join(root, "sample.git")],
                       check=True, env=self.env)

        with GitHTTPServer(root, self.env) as srv:
            self.work = self.new_dir("tester_cwd")
            self.prog("clone", f"{srv.url}/sample.git", "cloned")
        dest = os.path.join(self.work, "cloned")
        # "Check the contents of a random file"
        self.assertEqual(self.slurp(os.path.join(dest, "src/hello.txt")), "hello again\n")
        # "Read commit object attributes from the .git directory"
        head = self.git_out("rev-parse", "HEAD", cwd=dest).strip()
        self.assertEqual(head, self.git_out("rev-parse", "HEAD", cwd=src).strip())
        self.assertEqual(self.git_out("show", "--no-patch", "--format=%an|%ae|%s|%P", head, cwd=dest),
                         self.git_out("show", "--no-patch", "--format=%an|%ae|%s|%P", head, cwd=src))
        self.assertFsckClean(dest)
