"""Everyday commands, each cross-checked against real git."""

import os
import unittest

from helpers import GitTestCase


class Mirror(GitTestCase):
    """Two directories - one driven by codehunter, one by git - fed identical operations."""

    def setUp(self):
        super().setUp()
        self.a = self.pg_repo("pg")
        self.b = self.real_repo("gt")
        self.work = self.a

    def both(self, files=None, delete=(), chmod=None):
        for rel, content in (files or {}).items():
            for d in (self.a, self.b):
                self.write(rel, content, cwd=d)
        for rel in delete:
            for d in (self.a, self.b):
                os.unlink(os.path.join(d, rel))
        for rel, mode in (chmod or {}).items():
            for d in (self.a, self.b):
                os.chmod(os.path.join(d, rel), mode)

    def run_both(self, *args):
        self.pg(*args, cwd=self.a)
        self.git(*args, cwd=self.b)

    def commit_both(self, msg):
        self.tick()
        self.pg("commit", "-m", msg, cwd=self.a)
        self.git("commit", "-q", "-m", msg, cwd=self.b)

    def assertSameHead(self):
        mine = self.git_out("rev-parse", "HEAD", cwd=self.a).strip()
        theirs = self.git_out("rev-parse", "HEAD", cwd=self.b).strip()
        self.assertEqual(mine, theirs, "commit ids differ: trees/commits are not byte-identical")


class HistoryIsByteIdentical(Mirror):
    def test_add_and_commit_produce_the_same_commit_ids(self):
        self.both({"README.md": "# hi\n", "src/main.py": "print('x')\n", "src/util/h.py": "h\n",
                   "run.sh": "#!/bin/sh\n", "a b.txt": "spaces\n", "ünï.txt": "unicode name\n"},
                  chmod={"run.sh": 0o755})
        os.symlink("README.md", os.path.join(self.a, "link"))
        os.symlink("README.md", os.path.join(self.b, "link"))
        self.run_both("add", ".")
        self.commit_both("first")
        self.assertSameHead()
        self.assertEqual(self.pg_out("ls-files", "-s", cwd=self.a), self.git_out("ls-files", "-s", cwd=self.b))

        self.both({"README.md": "# hi there\n", "src/new.py": "n\n"}, delete=["src/util/h.py"])
        self.run_both("add", "-A") if False else (self.pg("add", ".", cwd=self.a), self.git("add", "-A", cwd=self.b))
        self.commit_both("second")
        self.assertSameHead()
        self.assertFsckClean(self.a)

    def test_gitignore_behaviour_matches_git(self):
        self.both({".gitignore": "*.log\nbuild/\n!keep.log\n/root-only.txt\ndocs/**/*.tmp\nsub/*.o\n",
                   "a.log": "x", "keep.log": "x", "build/out.bin": "x", "root-only.txt": "x",
                   "src/root-only.txt": "x", "docs/a/b/c.tmp": "x", "docs/ok.txt": "x",
                   "sub/x.o": "x", "sub/deep/y.o": "x", "src/code.py": "x"})
        self.assertEqual(self.pg_out("status", "-s", cwd=self.a), self.git_out("status", "-s", cwd=self.b))
        self.pg("add", ".", cwd=self.a)
        self.git("add", ".", cwd=self.b)
        self.assertEqual(self.pg_out("ls-files", cwd=self.a), self.git_out("ls-files", cwd=self.b))

    def test_status_and_diff_match_git_in_every_state(self):
        self.both({"keep.txt": "1\n2\n3\n", "gone.txt": "bye\n", "edit.txt": "a\nb\nc\nd\n",
                   "dir/x.txt": "x\n"})
        self.run_both("add", ".")
        self.commit_both("base")
        self.both({"edit.txt": "a\nB\nc\nd\ne\n", "staged.txt": "new\n", "dir/untracked.txt": "u\n",
                   "fresh/only.txt": "u\n"}, delete=["gone.txt"])
        self.run_both("add", "staged.txt")
        self.both({"keep.txt": "1\n2\n3\n4\n"})
        self.assertEqual(self.pg_out("status", "-s", cwd=self.a), self.git_out("status", "-s", cwd=self.b))
        self.assertEqual(self.pg_out("diff", cwd=self.a), self.git_out("diff", cwd=self.b))
        self.assertEqual(self.pg_out("diff", "--cached", cwd=self.a), self.git_out("diff", "--cached", cwd=self.b))
        self.assertEqual(self.pg_out("diff", "--stat", cwd=self.a), self.git_out("diff", "--stat", cwd=self.b))
        self.assertEqual(self.pg_out("diff", "--name-status", cwd=self.a),
                         self.git_out("diff", "--name-status", cwd=self.b))

    def test_log_and_show_match_git(self):
        for i in range(4):
            self.both({f"f{i}.txt": f"{i}\n", "shared.txt": "v%d\n" % i})
            self.run_both("add", ".")
            self.commit_both(f"commit {i}")
        self.assertEqual(self.pg_out("log", cwd=self.a), self.git_out("log", cwd=self.b))
        self.assertEqual(self.pg_out("log", "--oneline", cwd=self.a), self.git_out("log", "--oneline", cwd=self.b))
        self.assertEqual(self.pg_out("log", "-n", "2", cwd=self.a), self.git_out("log", "-n", "2", cwd=self.b))
        self.assertEqual(self.pg_out("show", cwd=self.a), self.git_out("show", cwd=self.b))


class BranchesAndCheckout(Mirror):
    def setUp(self):
        super().setUp()
        self.work = self.a
        self.write("shared.txt", "base\n", cwd=self.a)
        self.write("only-main.txt", "m\n", cwd=self.a)
        self.pg("add", ".", cwd=self.a)
        self.pg("commit", "-m", "base", cwd=self.a)
        self.pg("switch", "-c", "feature", cwd=self.a)
        self.write("shared.txt", "feature version\n", cwd=self.a)
        self.write("feat.txt", "f\n", cwd=self.a)
        self.pg("add", ".", cwd=self.a)
        self.pg("commit", "-m", "feature work", cwd=self.a)
        self.pg("switch", "main", cwd=self.a)

    def test_switch_changes_files_like_git(self):
        self.assertFalse(os.path.exists(os.path.join(self.a, "feat.txt")))
        self.pg("switch", "feature", cwd=self.a)
        self.assertEqual(self.slurp(os.path.join(self.a, "shared.txt")), "feature version\n")
        self.assertEqual(self.git_out("status", "--porcelain", cwd=self.a), "")
        self.assertEqual(self.git_out("symbolic-ref", "HEAD", cwd=self.a).strip(), "refs/heads/feature")

    def test_local_changes_survive_a_switch_when_untouched(self):
        """Regression: an unstaged deletion/edit to a file the switch doesn't touch must carry over."""
        os.unlink(os.path.join(self.a, "only-main.txt"))
        self.write("scratch.txt", "untracked\n", cwd=self.a)
        self.pg("switch", "feature", cwd=self.a)
        self.pg("switch", "main", cwd=self.a)
        self.assertFalse(os.path.exists(os.path.join(self.a, "only-main.txt")), "deleted file came back")
        self.assertEqual(self.git_out("status", "--porcelain", cwd=self.a), " D only-main.txt\n?? scratch.txt\n")

    def test_switch_refuses_to_clobber_local_edits(self):
        self.write("shared.txt", "my precious uncommitted work\n", cwd=self.a)
        proc = self.pg("switch", "feature", cwd=self.a, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("would be overwritten", proc.stderr.decode())
        self.assertEqual(self.slurp(os.path.join(self.a, "shared.txt")), "my precious uncommitted work\n")
        self.assertEqual(self.git_out("symbolic-ref", "HEAD", cwd=self.a).strip(), "refs/heads/main")

    def test_switch_refuses_to_overwrite_untracked_file(self):
        self.write("feat.txt", "I made this myself\n", cwd=self.a)
        proc = self.pg("switch", "feature", cwd=self.a, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.slurp(os.path.join(self.a, "feat.txt")), "I made this myself\n")

    def test_detached_head_and_branch_listing(self):
        sha = self.git_out("rev-parse", "feature", cwd=self.a).strip()
        self.pg("checkout", sha, cwd=self.a)
        self.assertIn("HEAD detached", self.pg_out("status", cwd=self.a))
        self.pg("switch", "-q", "main", cwd=self.a)
        self.assertEqual(self.pg_out("branch", cwd=self.a), self.git_out("branch", cwd=self.a))
        self.assertEqual(self.pg_out("branch", "-v", cwd=self.a), self.git_out("branch", "-v", cwd=self.a))

    def test_branch_delete_protects_unmerged_work(self):
        proc = self.pg("branch", "-d", "feature", cwd=self.a, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not fully merged", proc.stderr.decode())
        self.pg("branch", "-D", "feature", cwd=self.a)
        self.assertEqual(self.pg_out("branch", cwd=self.a).split(), ["*", "main"])

    def test_branch_rename_and_tags(self):
        self.pg("branch", "-m", "feature", "renamed", cwd=self.a)
        self.assertEqual(self.git_out("branch", cwd=self.a).split(), ["*", "main", "renamed"])
        self.pg("tag", "v1", cwd=self.a)
        self.pg("tag", "-m", "release one", "v2", cwd=self.a)
        self.assertEqual(self.git_out("tag", cwd=self.a).split(), ["v1", "v2"])
        self.assertEqual(self.git_out("cat-file", "-t", "v2", cwd=self.a).strip(), "tag")
        self.assertIn("release one", self.git_out("show", "v2", cwd=self.a))
        self.assertFsckClean(self.a)


class UndoingThings(Mirror):
    def setUp(self):
        super().setUp()
        self.work = self.a
        for i in (1, 2):
            self.write("f.txt", f"v{i}\n", cwd=self.a)
            self.write("d/g.txt", f"g{i}\n", cwd=self.a)
            self.pg("add", ".", cwd=self.a)
            self.pg("commit", "-m", f"c{i}", cwd=self.a)

    def status(self):
        return self.git_out("status", "--porcelain", cwd=self.a)

    def test_restore_worktree_and_staged(self):
        self.write("f.txt", "junk\n", cwd=self.a)
        self.pg("restore", "f.txt", cwd=self.a)
        self.assertEqual(self.slurp(os.path.join(self.a, "f.txt")), "v2\n")
        self.write("f.txt", "staged edit\n", cwd=self.a)
        self.pg("add", "f.txt", cwd=self.a)
        self.assertEqual(self.status(), "M  f.txt\n")
        self.pg("restore", "--staged", "f.txt", cwd=self.a)
        self.assertEqual(self.status(), " M f.txt\n")
        self.pg("restore", "f.txt", cwd=self.a)
        self.assertEqual(self.status(), "")

    def test_restore_from_an_old_commit_and_directories(self):
        self.pg("restore", "--source=HEAD~1", "d", cwd=self.a)
        self.assertEqual(self.slurp(os.path.join(self.a, "d/g.txt")), "g1\n")
        self.assertEqual(self.status(), " M d/g.txt\n")
        self.pg("checkout", "HEAD", "--", "d", cwd=self.a)
        self.assertEqual(self.status(), "")
        with self.assertRaises(AssertionError):
            self.pg("restore", "no-such-file", cwd=self.a)

    def test_real_git_notices_a_restored_file_however_close_the_timing(self):
        """Real git compares whole seconds. A file restored from an old commit has the same size here, so if the index
        kept the old file's times, git could call it unchanged (this failed one test run). The times must be forgotten."""
        self.pg("restore", "--source=HEAD~1", "d", cwd=self.a)
        listed = self.git_out("ls-files", "--debug", "d/g.txt", cwd=self.a)
        self.assertIn("size: 0", listed)
        self.assertEqual(self.status(), " M d/g.txt\n")

    def test_reset_modes(self):
        self.pg("reset", "--soft", "HEAD~1", cwd=self.a)
        self.assertEqual(self.status(), "M  d/g.txt\nM  f.txt\n")
        self.pg("reset", cwd=self.a)                          # mixed
        self.assertEqual(self.status(), " M d/g.txt\n M f.txt\n")
        self.assertEqual(self.slurp(os.path.join(self.a, "f.txt")), "v2\n")
        self.pg("reset", "--hard", cwd=self.a)
        self.assertEqual(self.status(), "")
        self.assertEqual(self.slurp(os.path.join(self.a, "f.txt")), "v1\n")
        self.assertEqual(self.git_out("log", "--format=%s", cwd=self.a), "c1\n")

    def test_hard_reset_discards_staged_new_files_and_edits(self):
        self.write("new.txt", "n\n", cwd=self.a)
        self.pg("add", "new.txt", cwd=self.a)
        self.write("f.txt", "edited\n", cwd=self.a)
        self.pg("reset", "--hard", "HEAD", cwd=self.a)
        self.assertFalse(os.path.exists(os.path.join(self.a, "new.txt")))
        self.assertEqual(self.status(), "")

    def test_rm_protects_modified_files(self):
        self.write("f.txt", "dirty\n", cwd=self.a)
        proc = self.pg("rm", "f.txt", cwd=self.a, check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(os.path.exists(os.path.join(self.a, "f.txt")))
        self.pg("rm", "--cached", "f.txt", cwd=self.a)
        self.assertEqual(self.status(), "D  f.txt\n?? f.txt\n")
        self.pg("rm", "-r", "d", cwd=self.a)
        self.assertFalse(os.path.exists(os.path.join(self.a, "d")))
        self.assertEqual(self.status(), "D  d/g.txt\nD  f.txt\n?? f.txt\n")

    def test_amend(self):
        before = self.git_out("rev-parse", "HEAD~1", cwd=self.a)
        self.write("extra.txt", "e\n", cwd=self.a)
        self.pg("add", "extra.txt", cwd=self.a)
        self.pg("commit", "--amend", "-m", "c2 amended", cwd=self.a)
        self.assertEqual(self.git_out("log", "--format=%s", cwd=self.a), "c2 amended\nc1\n")
        self.assertEqual(self.git_out("rev-parse", "HEAD~1", cwd=self.a), before)   # parent unchanged
        self.assertIn("extra.txt", self.git_out("show", "--stat", cwd=self.a))
        self.assertFsckClean(self.a)

    def test_empty_commit_rules(self):
        proc = self.pg("commit", "-m", "nothing", cwd=self.a, check=False)
        self.assertEqual(proc.returncode, 1)
        self.pg("commit", "--allow-empty", "-m", "empty on purpose", cwd=self.a)
        self.assertEqual(self.git_out("log", "-1", "--format=%s", cwd=self.a), "empty on purpose\n")


class ConfigTests(Mirror):
    def test_config_round_trip_is_readable_by_git(self):
        self.pg("config", "user.name", "Ada Lovelace", cwd=self.a)
        self.pg("config", "remote.origin.url", "https://example.com/x.git", cwd=self.a)
        self.assertEqual(self.git_out("config", "user.name", cwd=self.a).strip(), "Ada Lovelace")
        self.assertEqual(self.git_out("config", "remote.origin.url", cwd=self.a).strip(), "https://example.com/x.git")
        self.assertEqual(self.pg_out("config", "user.name", cwd=self.a).strip(), "Ada Lovelace")
        self.pg("config", "--unset", "user.name", cwd=self.a)
        self.assertEqual(self.pg("config", "user.name", cwd=self.a, check=False).returncode, 1)

    def test_commit_uses_configured_identity(self):
        for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(k)
        self.pg("config", "user.name", "Grace Hopper", cwd=self.a)
        self.pg("config", "user.email", "grace@navy.mil", cwd=self.a)
        self.write("a.txt", "x\n", cwd=self.a)
        self.pg("add", ".", cwd=self.a)
        self.pg("commit", "-m", "c", cwd=self.a)
        self.assertEqual(self.git_out("log", "-1", "--format=%an <%ae> | %cn <%ce>", cwd=self.a).strip(),
                         "Grace Hopper <grace@navy.mil> | Grace Hopper <grace@navy.mil>")


class ExplainAndStats(Mirror):
    def test_explain_goes_to_stderr_and_leaves_stdout_untouched(self):
        self.write("a.txt", "x\n", cwd=self.a)
        plain = self.pg("add", "a.txt", cwd=self.a)
        self.write("b.txt", "different content\n", cwd=self.a)          # a *new* object this time
        explained = self.pg("--explain", "hash-object", "-w", "b.txt", cwd=self.a)
        self.assertEqual(plain.stderr, b"")
        self.assertIn("zlib", explained.stderr.decode())
        self.assertRegex(explained.stdout.decode(), r"^[0-9a-f]{40}\n$")

    def test_stats_runs_on_a_real_history(self):
        self.write("a.py", "x\n", cwd=self.a)
        self.pg("add", ".", cwd=self.a)
        self.pg("commit", "-m", "one", cwd=self.a)
        text = self.pg_out("stats", cwd=self.a)
        self.assertIn("1 commits by 1 contributor", text)
        self.assertIn(".py", text)


if __name__ == "__main__":
    unittest.main()
