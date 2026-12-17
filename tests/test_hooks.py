"""codehunter runs <repository folder>/hooks/post-commit after a commit, like git does."""

import os
import stat
import unittest

from helpers import GitTestCase


class PostCommit(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.marker = os.path.join(self.tmp, "ran.txt")
        self.write("a.txt", "one\n")
        self.pg("add", ".")

    def hook(self, body, executable=True):
        path = os.path.join(self.work, os.environ["CODEHUNTER_REPO_DIR"], "hooks", "post-commit")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="\n") as f:
            f.write("#!/bin/sh\n" + body)
        if executable:
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    @unittest.skipIf(os.name == "nt", "needs the executable bit")
    def test_hook_runs_after_the_commit_with_the_new_commit_checked_out(self):
        self.hook(f'echo "$CODEHUNTER_HOOK $(git rev-parse HEAD 2>/dev/null || true)" > "{self.marker}"\n'
                  f'cat {os.environ["CODEHUNTER_REPO_DIR"]}/HEAD >> "{self.marker}"\n')
        self.pg("commit", "-m", "first")
        text = self.slurp(self.marker)
        self.assertTrue(text.startswith("post-commit"))
        self.assertIn("refs/heads/main", text)

    @unittest.skipIf(os.name == "nt", "needs the executable bit")
    def test_hook_sees_the_repository_as_its_working_directory(self):
        self.hook(f'pwd > "{self.marker}"\n')
        self.pg("commit", "-q", "-m", "first")                   # also runs for --quiet
        self.assertEqual(os.path.realpath(self.slurp(self.marker).strip()), os.path.realpath(self.work))

    @unittest.skipIf(os.name == "nt", "needs the executable bit")
    def test_a_failing_hook_does_not_undo_or_fail_the_commit(self):
        self.hook("echo boom >&2\nexit 7\n")
        proc = self.pg("commit", "-m", "first")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("boom", proc.stderr.decode())
        self.assertEqual(len(self.pg_out("rev-list", "HEAD").split()), 1)

    @unittest.skipIf(os.name == "nt", "needs the executable bit")
    def test_a_hook_that_is_not_executable_is_skipped_with_a_hint(self):
        self.hook(f'echo ran > "{self.marker}"\n', executable=False)
        proc = self.pg("commit", "-m", "first")
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("not marked executable", proc.stderr.decode())

    def test_no_hook_means_unchanged_output(self):
        proc = self.pg("commit", "-m", "first")
        self.assertEqual(proc.stderr.decode(), "")
        self.assertTrue(proc.stdout.decode().startswith("[main (root-commit)"))


if __name__ == "__main__":
    unittest.main()
