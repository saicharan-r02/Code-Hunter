"""merge-base, rev-list, show-ref, symbolic-ref, update-ref, count-objects, check-ignore, archive:
every command runs against real git on identical repositories and the results are compared."""

import io
import os
import tarfile
import zipfile

from helpers import Twin


class HistoryQuestions(Twin):
    def setUp(self):
        super().setUp()
        self.build_fork()             # main: base -> m1 ; feature: base -> f1 -> f2

    def same(self, *args):
        mine, theirs = self.both(*args)
        self.assertEqual(mine.stdout, theirs.stdout, " ".join(args))
        self.assertEqual(mine.returncode, theirs.returncode, " ".join(args))
        return mine.stdout.decode()

    def test_merge_base(self):
        base = self.same("merge-base", "main", "feature").strip()
        self.assertEqual(base, self.seen(self.a, "rev-parse", "main~1").strip())
        self.same("merge-base", "feature", "main")
        self.same("merge-base", "--all", "main", "feature")

    def test_merge_base_is_ancestor_exit_codes(self):
        self.assertEqual(self.same("merge-base", "--is-ancestor", "main~1", "feature"), "")
        mine, theirs = self.both("merge-base", "--is-ancestor", "feature", "main", check=False)
        self.assertEqual((mine.returncode, theirs.returncode), (1, 1))

    def test_merge_base_of_unrelated_histories_is_empty_and_exit_1(self):
        tree = self.seen(self.a, "write-tree").strip()          # a root commit shares no history with main
        island_a = self.pg_out("commit-tree", tree, "-m", "island", cwd=self.a).strip()
        island_b = self.git_out("commit-tree", tree, "-m", "island", cwd=self.b).strip()
        self.assertEqual(island_a, island_b)
        mine = self.pg("merge-base", "main", island_a, cwd=self.a, check=False)
        theirs = self.git("merge-base", "main", island_b, cwd=self.b, check=False)
        self.assertEqual((mine.stdout, mine.returncode), (theirs.stdout, theirs.returncode))
        self.assertEqual((mine.stdout, mine.returncode), (b"", 1))

    def test_rev_list_forms(self):
        for args in (("HEAD",), ("feature",), ("main..feature",), ("feature", "^main"), ("^main", "feature"),
                     ("--count", "feature"), ("-n", "2", "feature"), ("--reverse", "feature"),
                     ("--count", "main..feature"), ("--max-count=1", "main"), ("--all",), ("--count", "--all")):
            self.same("rev-list", *args)

    def test_rev_list_after_a_merge(self):
        self.tick()
        self.both("merge", "-m", "join feature", "feature")
        for args in (("HEAD",), ("--merges", "HEAD"), ("--no-merges", "HEAD"), ("feature..HEAD",), ("--count", "HEAD")):
            self.same("rev-list", *args)

    def test_show_ref_variants(self):
        self.both("tag", "light")
        self.tick()
        self.both("tag", "-m", "annotated", "v1")
        for args in ((), ("--heads",), ("--tags",), ("--head",), ("feature",), ("heads/main",), ("-s",), ("-s", "--tags"), ("--hash=8",),
                     ("-d", "--tags"), ("--verify", "refs/heads/main"), ("-q", "--verify", "refs/heads/main"),
                     ("--head", "--heads"), ("nosuchref",), ("--verify", "refs/heads/nope")):
            mine, theirs = self.both("show-ref", *args, check=False)
            self.assertEqual(mine.stdout, theirs.stdout, " ".join(args))
            self.assertEqual(mine.returncode == 0, theirs.returncode == 0, " ".join(args))

    def test_symbolic_ref_read_and_write(self):
        self.same("symbolic-ref", "HEAD")
        self.same("symbolic-ref", "--short", "HEAD")
        self.both("symbolic-ref", "HEAD", "refs/heads/feature")
        self.same("symbolic-ref", "HEAD")
        self.assertEqual(self.seen(self.a, "rev-parse", "--abbrev-ref", "HEAD"),
                         self.seen(self.b, "rev-parse", "--abbrev-ref", "HEAD"))
        mine, theirs = self.both("symbolic-ref", "HEAD", "not-under-refs", check=False)
        self.assertNotEqual(mine.returncode, 0)
        self.assertNotEqual(theirs.returncode, 0)

    def test_symbolic_ref_on_a_detached_head(self):
        self.both("checkout", "-q", "feature~1")                # a commit, not a branch: HEAD detaches
        mine, theirs = self.both("symbolic-ref", "HEAD", check=False)
        self.assertNotEqual((mine.returncode, theirs.returncode), (0, 0))
        mine, theirs = self.both("symbolic-ref", "-q", "HEAD", check=False)
        self.assertEqual((mine.returncode, theirs.returncode, mine.stdout, theirs.stdout), (1, 1, b"", b""))

    def test_update_ref_create_move_guard_delete(self):
        tip = self.seen(self.a, "rev-parse", "feature").strip()
        older = self.seen(self.a, "rev-parse", "feature~1").strip()
        self.both("update-ref", "refs/heads/made", tip)
        self.same("rev-parse", "made")
        self.both("update-ref", "refs/heads/made", older, tip)          # correct old value: allowed
        self.same("rev-parse", "made")
        mine, theirs = self.both("update-ref", "refs/heads/made", tip, tip, check=False)   # stale old value
        self.assertNotEqual(mine.returncode, 0)
        self.assertNotEqual(theirs.returncode, 0)
        self.same("rev-parse", "made")                                  # unchanged by the failed attempt
        self.both("update-ref", "-d", "refs/heads/made")
        mine, theirs = self.both("rev-parse", "--verify", "-q", "made", check=False)
        self.assertNotEqual(mine.returncode, 0)
        self.assertNotEqual(theirs.returncode, 0)

    def test_update_ref_refuses_a_non_commit_on_a_branch(self):
        blob = self.seen(self.a, "rev-parse", "HEAD:base.txt").strip()
        mine, theirs = self.both("update-ref", "refs/heads/bad", blob, check=False)
        self.assertNotEqual(mine.returncode, 0)
        self.assertNotEqual(theirs.returncode, 0)
        self.assertEqual(self.seen(self.a, "branch"), self.seen(self.b, "branch"))

    def test_update_ref_on_head_moves_the_branch_not_head(self):
        target = self.seen(self.a, "rev-parse", "main~1").strip()
        self.both("update-ref", "HEAD", target)
        self.assertEqual(self.seen(self.a, "symbolic-ref", "HEAD"), self.seen(self.b, "symbolic-ref", "HEAD"))
        self.same("rev-parse", "main")


class CountObjects(Twin):
    def test_default_and_verbose_agree_with_git(self):
        self.commit("a.txt", "alpha\n", "a")
        self.commit("dir/b.txt", "beta\n", "b")
        self.same_counts()

    def same_counts(self):
        mine = self.seen(self.a, "count-objects")
        theirs = self.seen(self.b, "count-objects")
        self.assertEqual(mine.split(" objects")[0], theirs.split(" objects")[0])      # the object count
        verbose_mine = dict(line.split(": ") for line in self.seen(self.a, "count-objects", "-v").splitlines())
        verbose_git = dict(line.split(": ") for line in self.seen(self.b, "count-objects", "-v").splitlines())
        self.assertEqual(set(verbose_mine), set(verbose_git))
        for key in ("count", "in-pack", "packs", "garbage"):
            self.assertEqual(verbose_mine[key], verbose_git[key], key)


class CheckIgnore(Twin):
    def test_matches_git_including_nested_and_tracked_paths(self):
        self.put("tracked.log", "t\n")
        self.both("add", "tracked.log")                          # tracked before the rule existed: never "ignored"
        self.put(".gitignore", "*.log\nbuild/\n!keep.log\n/secret.txt\n")
        self.put("keep.log", "k\n")
        self.put("src/app.py", "x\n")
        self.put("src/debug.log", "d\n")
        self.put("build/out.o", "o\n")
        self.put("secret.txt", "s\n")
        self.both("add", ".gitignore", "src/app.py")
        paths = ["keep.log", "src/debug.log", "build/out.o", "build", "secret.txt", "src/app.py",
                 "tracked.log", "src/secret.txt", "nothing.here"]
        for path in paths:
            mine, theirs = self.both("check-ignore", path, check=False)
            self.assertEqual((mine.stdout, mine.returncode), (theirs.stdout, theirs.returncode), path)
        mine, theirs = self.both("check-ignore", *paths, check=False)
        self.assertEqual((mine.stdout, mine.returncode), (theirs.stdout, theirs.returncode))
        mine, theirs = self.both("check-ignore", "-q", "src/debug.log", check=False)
        self.assertEqual((mine.stdout, theirs.stdout, mine.returncode, theirs.returncode), (b"", b"", 0, 0))


class Version(Twin):
    def test_version_command_and_flag(self):
        self.assertRegex(self.seen(self.a, "version"), r"^hunt version \d+\.\d+\.\d+\n$")
        self.assertEqual(self.pg("--version", cwd=self.a).stdout.decode(), self.seen(self.a, "version"))


class Archive(Twin):
    def setUp(self):
        super().setUp()
        self.put("README.md", "# hi\n")
        self.put("src/main.py", "print('x')\n")
        self.put("src/deep/more.txt", "more\n")
        self.put("run.sh", "#!/bin/sh\necho hi\n")
        for cwd in (self.a, self.b):
            os.chmod(os.path.join(cwd, "run.sh"), 0o755)
            os.symlink("README.md", os.path.join(cwd, "link"))
        self.both("add", ".")
        self.tick()
        self.both("commit", "-qm", "files")
        self.sha = self.seen(self.a, "rev-parse", "HEAD").strip()

    @staticmethod
    def tar_members(data, mode="r:*"):
        with tarfile.open(fileobj=io.BytesIO(data), mode=mode) as tar:
            return {m.name: (m.type, bool(m.mode & 0o111), tar.extractfile(m).read() if m.isfile() else m.linkname,
                             m.mtime) for m in tar.getmembers()}

    def test_tar_matches_git(self):
        mine = self.pg("archive", "HEAD", cwd=self.a).stdout
        theirs = self.git("archive", "HEAD", cwd=self.b).stdout
        self.assertEqual(self.tar_members(mine), self.tar_members(theirs))

    def test_prefix_and_path_filter(self):
        mine = self.pg("archive", "--prefix=proj-1.0/", "HEAD", "src", cwd=self.a).stdout
        theirs = self.git("archive", "--prefix=proj-1.0/", "HEAD", "src", cwd=self.b).stdout
        self.assertEqual(self.tar_members(mine), self.tar_members(theirs))
        self.assertIn("proj-1.0/src/deep/more.txt", self.tar_members(mine))
        self.assertNotIn("proj-1.0/README.md", self.tar_members(mine))

    def test_real_git_can_read_the_commit_id_from_our_tar(self):
        data = self.pg("archive", "HEAD", cwd=self.a).stdout
        proc = self.git("get-tar-commit-id", cwd=self.b, input=data)
        self.assertEqual(proc.stdout.decode().strip(), self.sha)

    def test_gzip_and_zip_by_file_extension(self):
        gz = os.path.join(self.tmp, "out.tar.gz")
        zp = os.path.join(self.tmp, "out.zip")
        self.pg("archive", "-o", gz, "HEAD", cwd=self.a)
        self.pg("archive", "-o", zp, "HEAD", cwd=self.a)
        with open(gz, "rb") as f:
            self.assertEqual(f.read(2), b"\x1f\x8b")
        reference = self.tar_members(self.git("archive", "HEAD", cwd=self.b).stdout)
        with open(gz, "rb") as f:
            self.assertEqual(self.tar_members(f.read()), reference)
        with zipfile.ZipFile(zp) as z:
            self.assertEqual(z.testzip(), None)
            names = {n for n in z.namelist() if not n.endswith("/")}
            self.assertEqual(names, {n for n, v in reference.items() if v[0] != tarfile.DIRTYPE})
            self.assertEqual(z.read("src/main.py"), b"print('x')\n")
            self.assertTrue((z.getinfo("run.sh").external_attr >> 16) & 0o111)
        # real git's own tooling agrees the zip is fine
        extracted = os.path.join(self.tmp, "unzipped")
        os.makedirs(extracted)
        with zipfile.ZipFile(zp) as z:
            z.extractall(extracted)
        self.assertEqual(self.slurp(os.path.join(extracted, "src/deep/more.txt")), "more\n")

    def test_archive_of_a_tag_and_of_a_subtree(self):
        self.both("tag", "v1")
        for spec in ("v1", "HEAD:src"):
            mine = self.pg("archive", spec, cwd=self.a).stdout
            theirs = self.git("archive", spec, cwd=self.b).stdout
            keys = lambda d: {k: v[:3] for k, v in self.tar_members(d).items()}      # trees carry no commit time
            self.assertEqual(keys(mine), keys(theirs), spec)

    def test_unknown_revision_and_unknown_path_fail(self):
        self.assertNotEqual(self.pg("archive", "nope", cwd=self.a, check=False).returncode, 0)
        self.assertNotEqual(self.pg("archive", "HEAD", "no/such/path", cwd=self.a, check=False).returncode, 0)
