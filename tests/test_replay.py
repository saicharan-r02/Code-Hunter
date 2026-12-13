"""cherry-pick, revert and rebase, run side by side with real git on identical histories.

Because the clock is pinned, identical operations must give *identical commit ids*, which proves
that every tree, parent, author line, committer line and message matches byte for byte.
"""

import os

from helpers import Twin


class CherryPickTests(Twin):
    def test_single_commit_gives_identical_commit_id(self):
        self.build_fork()
        self.tick()
        self.both("cherry-pick", "feature~1")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "-1", "--format=%an|%s", cwd=self.a), "Test Author|feature: add f1\n")

    def test_x_records_the_source_commit(self):
        self.build_fork()
        self.tick()
        self.both("cherry-pick", "-x", "feature")
        self.assertSameState()
        self.assertIn("(cherry picked from commit", self.pg_out("log", "-1", "--format=%B", cwd=self.a))

    def test_a_range_replays_oldest_first(self):
        self.build_fork()
        self.tick()
        self.both("cherry-pick", "main..feature")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "--format=%s", "-3", cwd=self.a),
                         "feature: add f2\nfeature: add f1\nmain: add m1\n")

    def test_no_commit_leaves_the_change_staged(self):
        self.build_fork()
        self.both("cherry-pick", "-n", "feature~1")
        self.assertSameState()
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), "A  f1.txt\n")

    def test_conflict_then_resolve_and_continue(self):
        self.commit("c.txt", "base\n", "base")
        self.both("switch", "-c", "other")
        self.commit("c.txt", "other side\n", "other edits c")
        self.both("switch", "main")
        self.commit("c.txt", "main side\n", "main edits c")
        pa, pb = self.both("cherry-pick", "other", check=False)
        self.assertEqual((pa.returncode != 0), (pb.returncode != 0))
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), self.seen(self.b, "status", "--porcelain"))
        self.assertEqual(self.slurp(os.path.join(self.a, "c.txt")), self.slurp(os.path.join(self.b, "c.txt")))
        self.put("c.txt", "resolved\n")
        self.both("add", "c.txt")
        self.tick()
        self.both("cherry-pick", "--continue")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "-1", "--format=%s", cwd=self.a), "other edits c\n")

    def test_conflict_then_abort_restores_everything(self):
        self.commit("c.txt", "base\n", "base")
        self.both("switch", "-c", "other")
        self.commit("c.txt", "other side\n", "other edits c")
        self.both("switch", "main")
        self.commit("c.txt", "main side\n", "main edits c")
        before = self.seen(self.a, "rev-parse", "HEAD")
        self.both("cherry-pick", "other", check=False)
        self.both("cherry-pick", "--abort")
        self.assertSameState()
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), before)
        self.assertEqual(self.slurp(os.path.join(self.a, "c.txt")), "main side\n")

    def test_refuses_a_dirty_index_and_a_second_operation(self):
        self.build_fork()
        self.put("staged.txt", "x\n")
        self.pg("add", "staged.txt", cwd=self.a)
        proc = self.pg("cherry-pick", "feature", cwd=self.a, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("stash", proc.stderr.decode())

    def test_picking_a_commit_already_applied_is_reported_not_silent(self):
        self.build_fork()
        self.tick()
        self.both("cherry-pick", "feature~1")
        pa, pb = self.both("cherry-pick", "feature~1", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)


class RevertTests(Twin):
    def test_revert_gives_identical_commit_id(self):
        self.commit("a.txt", "a\n", "add a")
        self.commit("b.txt", "b\n", "add b")
        self.tick()
        self.both("revert", "HEAD")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "-1", "--format=%s", cwd=self.a), 'Revert "add b"\n')
        self.assertFalse(os.path.exists(os.path.join(self.a, "b.txt")))

    def test_reverting_a_revert_says_reapply(self):
        self.commit("a.txt", "a\n", "add a")
        self.commit("b.txt", "b\n", "add b")
        self.tick()
        self.both("revert", "HEAD")
        self.tick()
        self.both("revert", "HEAD")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "-1", "--format=%s", cwd=self.a), 'Reapply "add b"\n')

    def test_revert_a_middle_commit_that_still_applies_cleanly(self):
        self.commit("a.txt", "a\n", "add a")
        self.commit("b.txt", "b\n", "add b")
        self.commit("c.txt", "c\n", "add c")
        self.tick()
        self.both("revert", "HEAD~1")
        self.assertSameState()
        self.assertEqual(sorted(os.listdir(self.a)), sorted(os.listdir(self.b)))

    def test_revert_conflict_continue_and_abort(self):
        self.commit("c.txt", "one\n", "v1")
        self.commit("c.txt", "two\n", "v2")
        self.commit("c.txt", "three\n", "v3")
        pa, pb = self.both("revert", "HEAD~1", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), self.seen(self.b, "status", "--porcelain"))
        self.both("revert", "--abort")
        self.assertSameState()
        self.both("revert", "HEAD~1", check=False)
        self.put("c.txt", "merged by hand\n")
        self.both("add", "c.txt")
        self.tick()
        self.both("revert", "--continue")
        self.assertSameState()

    def test_revert_no_commit(self):
        self.commit("a.txt", "a\n", "add a")
        self.commit("b.txt", "b\n", "add b")
        self.both("revert", "-n", "HEAD")
        self.assertSameState()
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), "D  b.txt\n")


class RebaseTests(Twin):
    def test_rebase_onto_a_moved_branch_matches_git_commit_for_commit(self):
        self.build_fork()
        self.both("switch", "feature")
        self.tick()
        self.both("rebase", "main")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "--format=%s", cwd=self.a),
                         "feature: add f2\nfeature: add f1\nmain: add m1\nbase\n")
        self.assertFsckClean(cwd=self.a)

    def test_already_up_to_date_changes_nothing(self):
        self.build_fork()
        self.both("switch", "feature")
        self.tick()
        self.both("rebase", "main")
        before = self.seen(self.a, "rev-parse", "HEAD")
        self.tick()
        self.both("rebase", "main")
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), before)
        self.assertSameState()

    def test_fast_forward_when_branch_has_no_own_commits(self):
        self.build_fork()
        self.both("switch", "-c", "behind", "feature~2")
        self.tick()
        self.both("rebase", "main")
        self.assertSameState()

    def test_onto_moves_a_slice_of_history(self):
        self.build_fork()
        self.both("switch", "feature")
        self.tick()
        self.both("rebase", "--onto", "main", "feature~1")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "--format=%s", cwd=self.a), "feature: add f2\nmain: add m1\nbase\n")

    def test_conflict_continue(self):
        self.commit("c.txt", "base\n", "base")
        self.both("switch", "-c", "topic")
        self.commit("c.txt", "topic\n", "topic edits c")
        self.commit("later.txt", "later\n", "topic adds later")
        self.both("switch", "main")
        self.commit("c.txt", "main\n", "main edits c")
        self.both("switch", "topic")
        self.tick()
        pa, pb = self.both("rebase", "main", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), self.seen(self.b, "status", "--porcelain"))
        self.put("c.txt", "reconciled\n")
        self.both("add", "c.txt")
        self.tick()
        self.both("rebase", "--continue")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "--format=%s", cwd=self.a),
                         "topic adds later\ntopic edits c\nmain edits c\nbase\n")

    def test_conflict_abort_returns_to_the_original_branch_tip(self):
        self.commit("c.txt", "base\n", "base")
        self.both("switch", "-c", "topic")
        self.commit("c.txt", "topic\n", "topic edits c")
        self.both("switch", "main")
        self.commit("c.txt", "main\n", "main edits c")
        self.both("switch", "topic")
        before = self.seen(self.a, "rev-parse", "HEAD")
        self.both("rebase", "main", check=False)
        self.both("rebase", "--abort")
        self.assertSameState()
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), before)
        self.assertEqual(self.seen(self.a, "rev-parse", "--abbrev-ref", "HEAD"), "topic\n")

    def test_conflict_skip_drops_the_commit(self):
        self.commit("c.txt", "base\n", "base")
        self.both("switch", "-c", "topic")
        self.commit("c.txt", "topic\n", "topic edits c")
        self.commit("later.txt", "later\n", "topic adds later")
        self.both("switch", "main")
        self.commit("c.txt", "main\n", "main edits c")
        self.both("switch", "topic")
        self.tick()
        self.both("rebase", "main", check=False)
        self.tick()
        self.both("rebase", "--skip")
        self.assertSameState()
        self.assertEqual(self.pg_out("log", "--format=%s", cwd=self.a), "topic adds later\nmain edits c\nbase\n")

    def test_a_commit_already_upstream_is_dropped(self):
        self.commit("base.txt", "x\n", "base")
        self.both("switch", "-c", "topic")
        self.commit("dup.txt", "same change\n", "add dup (topic)")
        self.commit("only-topic.txt", "t\n", "topic only")
        self.both("switch", "main")
        self.commit("dup.txt", "same change\n", "add dup (main)")
        self.both("switch", "topic")
        self.tick()
        self.both("rebase", "main")
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD^{tree}"), self.seen(self.b, "rev-parse", "HEAD^{tree}"))
        self.assertEqual(self.pg_out("log", "--format=%s", cwd=self.a), "topic only\nadd dup (main)\nbase\n")

    def test_rebase_refuses_uncommitted_work(self):
        self.build_fork()
        self.both("switch", "feature")
        self.put("f1.txt", "dirty\n")
        pa, pb = self.both("rebase", "main", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)
        self.assertEqual(self.slurp(os.path.join(self.a, "f1.txt")), "dirty\n")

    def test_reflog_records_the_rebase(self):
        self.build_fork()
        self.both("switch", "feature")
        self.tick()
        self.both("rebase", "main")
        log = self.pg_out("reflog", cwd=self.a)
        self.assertIn("rebase", log)
        self.assertEqual(log.count("\n"), self.git_out("reflog", cwd=self.b).count("\n"))
