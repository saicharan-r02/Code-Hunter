"""merge: the three-way engine and the full command, cross-checked against git."""

import os
import random
import subprocess
import tempfile
import unittest

from helpers import GitTestCase
from codehunter.merge3 import merge3


def _edit(lines, rng):
    lines = list(lines)
    for _ in range(rng.randint(0, 3)):
        op = rng.choice("rid")
        if op == "i" or not lines:
            lines.insert(rng.randint(0, len(lines)), f"new{rng.randint(0, 99)}\n")
        elif op == "r":
            lines[rng.randrange(len(lines))] = f"chg{rng.randint(0, 99)}\n"
        else:
            del lines[rng.randrange(len(lines))]
    return lines


class Merge3AgainstGit(unittest.TestCase):
    def test_random_edits_agree_with_git_merge_file(self):
        rng = random.Random(1234)
        tmp = tempfile.mkdtemp()
        clean_cases = 0
        for n in range(300):
            base = [f"line{i}\n" for i in range(rng.randint(1, 14))]
            ours, theirs = _edit(base, rng), _edit(base, rng)
            mine, conflicted = merge3(base, ours, theirs)
            for name, lines in (("b", base), ("o", ours), ("t", theirs)):
                with open(os.path.join(tmp, name), "w") as f:
                    f.write("".join(lines))
            ref = subprocess.run(["git", "merge-file", "-p", "o", "b", "t"], cwd=tmp,
                                 capture_output=True, text=True)
            self.assertEqual(conflicted, ref.returncode > 0, f"case {n}: {base} {ours} {theirs}")
            if not conflicted:
                clean_cases += 1
                self.assertEqual("".join(mine), ref.stdout, f"case {n}")
        self.assertGreater(clean_cases, 100)          # make sure the fuzz exercised clean merges

    def test_conflict_markers_even_without_trailing_newline(self):
        merged, conflicted = merge3(["a\n"], ["a ours"], ["a theirs"], "HEAD", "topic")
        self.assertTrue(conflicted)
        self.assertEqual("".join(merged),
                         "<<<<<<< HEAD\na ours\n=======\na theirs\n>>>>>>> topic\n")


class MergeCommand(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo("w")
        self.write("a.txt", "one\ntwo\nthree\nfour\nfive\nsix\n")
        self.write("d.txt", "doc\n")
        self.write("gone.txt", "x\n")
        self.pg("add", ".")
        self.pg("commit", "-m", "base")
        self.pg("branch", "topic")

    def commit(self, msg):
        self.tick()
        self.pg("add", ".")
        self.pg("commit", "-m", msg)

    def on_topic(self, fn):
        self.pg("switch", "topic")
        fn()
        self.pg("switch", "main")

    def twin(self):
        """A real-git copy of the repo in its current state, to run the same merge on."""
        copy = os.path.join(self.tmp, "twin")
        subprocess.run(["cp", "-a", self.work, copy], check=True)
        return copy

    # ------------------------------------------------------------------
    def test_clean_merge_creates_the_same_commit_as_git(self):
        self.write("a.txt", "ONE\ntwo\nthree\nfour\nfive\nsix\n")
        self.commit("main edit")
        self.on_topic(lambda: (self.write("a.txt", "one\ntwo\nthree\nfour\nfive\nSIX\n"),
                               self.write("new.txt", "n\n"), self.commit("topic edit")))
        twin = self.twin()
        self.tick()
        self.pg("merge", "-m", "join topic", "topic")
        self.git("merge", "-q", "--no-ff", "-m", "join topic", "topic", cwd=twin)
        self.assertEqual(self.git_out("rev-parse", "HEAD"), self.git_out("rev-parse", "HEAD", cwd=twin))
        self.assertEqual(self.slurp(os.path.join(self.work, "a.txt")), "ONE\ntwo\nthree\nfour\nfive\nSIX\n")
        self.assertFsckClean()

    def test_conflicting_merge_leaves_the_same_state_as_git(self):
        self.write("d.txt", "main-edit\n")
        os.unlink(os.path.join(self.work, "gone.txt"))
        self.commit("main")
        self.on_topic(lambda: (self.write("d.txt", "topic-edit\n"), self.write("gone.txt", "changed\n"),
                               self.commit("topic")))
        twin = self.twin()
        proc = self.pg("merge", "topic", check=False)
        self.assertEqual(proc.returncode, 1)
        self.git("merge", "topic", cwd=twin, check=False)
        self.assertEqual(self.git_out("status", "--porcelain"), self.git_out("status", "--porcelain", cwd=twin))
        self.assertEqual(self.git_out("ls-files", "-s", "-u"), self.git_out("ls-files", "-s", "-u", cwd=twin))
        for name in ("d.txt", "gone.txt"):
            self.assertEqual(self.slurp(os.path.join(self.work, name)),
                             self.slurp(os.path.join(twin, name)), name)
        self.assertEqual(self.pg_out("status", "-s"), self.git_out("status", "-s"))

        # can't commit until resolved
        blocked = self.pg("commit", "-m", "too early", check=False)
        self.assertNotEqual(blocked.returncode, 0)
        # resolve: keep a merged d.txt, accept the deletion of gone.txt
        self.write("d.txt", "resolved\n")
        self.pg("add", "d.txt")
        self.pg("rm", "-f", "gone.txt")
        self.assertEqual(self.pg_out("status", "-s"), self.git_out("status", "-s"))
        self.pg("commit", "-m", "merged")
        parents = self.git_out("log", "-1", "--format=%P").split()
        self.assertEqual(len(parents), 2)
        self.assertFalse(os.path.exists(os.path.join(self.git_dir_of(), "MERGE_HEAD")))
        self.assertFsckClean()

    def git_dir_of(self):
        return os.path.join(self.work, ".git")

    def test_abort_restores_everything(self):
        self.write("d.txt", "main-edit\n")
        self.commit("main")
        self.on_topic(lambda: (self.write("d.txt", "topic-edit\n"), self.write("new.txt", "n\n"),
                               self.commit("topic")))
        before = self.git_out("rev-parse", "HEAD")
        self.pg("merge", "topic", check=False)
        self.pg("merge", "--abort")
        self.assertEqual(self.git_out("rev-parse", "HEAD"), before)
        self.assertEqual(self.git_out("status", "--porcelain"), "")
        self.assertFalse(os.path.exists(os.path.join(self.work, "new.txt")))
        self.assertEqual(self.slurp(os.path.join(self.work, "d.txt")), "main-edit\n")
        self.assertNotEqual(self.pg("merge", "--abort", check=False).returncode, 0)

    def test_fast_forward_and_already_up_to_date(self):
        self.on_topic(lambda: (self.write("ff.txt", "x\n"), self.commit("topic")))
        self.pg("merge", "topic")
        self.assertEqual(self.git_out("rev-parse", "HEAD"), self.git_out("rev-parse", "topic"))
        self.assertTrue(os.path.exists(os.path.join(self.work, "ff.txt")))
        self.assertIn("Already up to date", self.pg_out("merge", "topic"))
        self.assertEqual(len(self.git_out("log", "--format=%P", "-1").split()), 1)   # no merge commit

    def test_no_ff_forces_a_merge_commit(self):
        self.on_topic(lambda: (self.write("ff.txt", "x\n"), self.commit("topic")))
        self.pg("merge", "--no-ff", "topic")
        self.assertEqual(len(self.git_out("log", "--format=%P", "-1").split()), 2)

    def test_merge_refuses_to_clobber_uncommitted_work_but_allows_unrelated_edits(self):
        self.write("gone.txt", "main side\n")           # main diverges on a *different* file...
        self.commit("main")
        self.on_topic(lambda: (self.write("d.txt", "topic\n"), self.commit("topic")))   # ...so merge is clean
        self.write("d.txt", "my local edit\n")
        proc = self.pg("merge", "topic", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.slurp(os.path.join(self.work, "d.txt")), "my local edit\n")
        self.assertNotIn("MERGE_HEAD", os.listdir(self.git_dir_of()))
        self.pg("restore", "d.txt")
        self.write("a.txt", "an unrelated local edit\n")      # file the merge doesn't touch
        # unstaged edits to files the merge doesn't touch are fine:
        self.pg("merge", "topic", "-m", "ok")
        self.assertEqual(self.slurp(os.path.join(self.work, "a.txt")), "an unrelated local edit\n")

    def test_unrelated_histories_are_refused(self):
        other = self.pg_repo("other")
        self.write("z.txt", "z\n", cwd=other)
        self.pg("add", ".", cwd=other)
        self.tick()
        self.pg("commit", "-m", "alien", cwd=other)
        self.git("fetch", "-q", other, "main:alien")
        proc = self.pg("merge", "alien", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unrelated histories", proc.stderr.decode())


if __name__ == "__main__":
    unittest.main()
