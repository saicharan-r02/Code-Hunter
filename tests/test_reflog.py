"""The reflog must be written in git's format: real git reads ours, we read git's."""

import os

from helpers import GitTestCase


class ReflogTests(GitTestCase):
    def build(self):
        d = self.pg_repo("r")
        for i, name in enumerate(("a", "b")):
            self.write(f"{name}.txt", f"{name}\n", cwd=d)
            self.pg("add", ".", cwd=d)
            self.tick()
            self.pg("commit", "-m", f"add {name}", cwd=d)
        self.pg("switch", "-c", "feature", cwd=d)
        self.write("f.txt", "f\n", cwd=d)
        self.pg("add", ".", cwd=d)
        self.tick()
        self.pg("commit", "-m", "feature work", cwd=d)
        self.pg("switch", "main", cwd=d)
        self.tick()
        self.pg("merge", "feature", cwd=d)
        self.pg("reset", "--hard", "HEAD~1", cwd=d)
        return d

    def test_real_git_reads_our_reflog_identically(self):
        d = self.build()
        ours = self.pg_out("reflog", cwd=d)
        theirs = self.git_out("reflog", cwd=d)
        self.assertEqual(ours, theirs)
        self.assertIn("checkout: moving from feature to main", ours)
        self.assertIn("commit (initial): add a", ours)
        self.assertIn("reset: moving to HEAD~1", ours)

    def test_branch_reflog_and_at_syntax_agree_with_git(self):
        d = self.build()
        self.assertEqual(self.pg_out("reflog", "main", cwd=d), self.git_out("reflog", "main", cwd=d))
        for spec in ("HEAD@{0}", "HEAD@{1}", "HEAD@{3}", "main@{1}", "@{2}", "HEAD@{1}~1"):
            self.assertEqual(self.pg_out("rev-parse", spec, cwd=d).strip(),
                             self.git_out("rev-parse", spec, cwd=d).strip(), spec)

    def test_we_read_a_reflog_written_by_real_git(self):
        d = self.real_repo("g")
        self.write("x.txt", "x\n", cwd=d)
        self.git("add", ".", cwd=d)
        self.git("commit", "-qm", "one", cwd=d)
        self.write("y.txt", "y\n", cwd=d)
        self.git("add", ".", cwd=d)
        self.git("commit", "-qm", "two", cwd=d)
        self.git("reset", "-q", "--hard", "HEAD~1", cwd=d)
        self.assertEqual(self.pg_out("reflog", cwd=d), self.git_out("reflog", cwd=d))
        self.assertEqual(self.pg_out("rev-parse", "HEAD@{1}", cwd=d), self.git_out("rev-parse", "HEAD@{1}", cwd=d))

    def test_deleting_a_branch_removes_its_log_and_too_old_entry_is_an_error(self):
        d = self.build()
        self.pg("branch", "-D", "feature", cwd=d)
        self.assertFalse(os.path.exists(os.path.join(d, ".git/logs/refs/heads/feature")))
        proc = self.pg("rev-parse", "HEAD@{99}", cwd=d, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("only has", proc.stderr.decode())
        self.assertEqual(self.git("fsck", "--strict", cwd=d, check=False).returncode, 0)

    def test_renaming_a_branch_keeps_its_history(self):
        d = self.build()
        self.pg("branch", "-m", "feature", "topic", cwd=d)
        self.assertEqual(self.pg_out("reflog", "topic", cwd=d), self.git_out("reflog", "topic", cwd=d))
        self.assertIn("feature work", self.pg_out("reflog", "topic", cwd=d))
