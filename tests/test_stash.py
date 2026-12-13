"""stash, checked against real git in both directions (our stashes are readable by git, and vice versa)."""

import os

from helpers import Twin
from test_extras import tree_listing


class StashTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit("a.txt", "a1\na2\na3\n", "add a")
        self.commit("b.txt", "b\n", "add b")
        self.commit("c.txt", "c\n", "add c")

    def make_mess(self):
        """modified+unstaged, staged edit, staged new file, staged delete, plus an untracked file."""
        self.put("a.txt", "a1\na2 edited\na3\n")                 # unstaged edit
        self.put("c.txt", "c staged\n")
        self.both("add", "c.txt")                                # staged edit
        self.put("c.txt", "c staged\nthen more\n")               # ...and edited again afterwards
        self.put("new.txt", "brand new\n")
        self.both("add", "new.txt")                              # staged new file
        self.both("rm", "-q", "b.txt")                           # staged delete
        self.put("loose.txt", "untracked\n")

    def same(self, what=""):
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), self.seen(self.b, "status", "--porcelain"), what)
        self.assertEqual(tree_listing(self.a), tree_listing(self.b), what)
        self.assertEqual(self.seen(self.a, "stash", "list"), self.seen(self.b, "stash", "list"), what)

    def test_push_gives_the_same_commits_as_git_and_a_clean_tree(self):
        self.make_mess()
        self.tick()
        pa, pb = self.both("stash", "push")
        self.assertEqual(pa.stdout, pb.stdout)
        self.same("after push")
        self.assertEqual(self.seen(self.a, "rev-parse", "refs/stash"), self.seen(self.b, "rev-parse", "refs/stash"))
        for parent in ("refs/stash^1", "refs/stash^2"):
            self.assertEqual(self.seen(self.a, "rev-parse", parent), self.seen(self.b, "rev-parse", parent), parent)
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), "?? loose.txt\n")
        self.assertFsckClean(cwd=self.a)

    def test_apply_restores_changes_unstaged_except_new_files(self):
        self.make_mess()
        self.tick()
        self.both("stash", "push")
        self.both("stash", "apply", "-q")
        self.same("after apply")
        self.assertIn(" M a.txt", self.seen(self.a, "status", "--porcelain"))
        self.assertIn("A  new.txt", self.seen(self.a, "status", "--porcelain"))
        self.assertEqual(self.seen(self.a, "stash", "list").count("\n"), 1)         # apply keeps the stash

    def test_pop_restores_and_drops(self):
        self.make_mess()
        self.tick()
        self.both("stash", "push")
        self.both("stash", "pop", "-q")
        self.same("after pop")
        self.assertEqual(self.seen(self.a, "stash", "list"), "")
        self.assertFalse(os.path.exists(os.path.join(self.a, ".git/refs/stash")))

    def test_message_flag_and_default_message(self):
        self.put("a.txt", "changed\n")
        self.tick()
        self.both("stash", "push", "-m", "my experiment")
        self.same()
        self.assertEqual(self.seen(self.a, "stash", "list"), "stash@{0}: On main: my experiment\n")
        self.put("a.txt", "changed again\n")
        self.tick()
        self.both("stash")
        self.assertEqual(self.seen(self.a, "stash", "list").splitlines()[0],
                         self.seen(self.b, "stash", "list").splitlines()[0])
        self.assertIn("WIP on main:", self.seen(self.a, "stash", "list"))

    def test_include_untracked(self):
        self.put("a.txt", "changed\n")
        self.put("deep/dir/note.txt", "note\n")
        self.put("loose.txt", "loose\n")
        self.tick()
        self.both("stash", "push", "-u")
        self.same("after push -u")
        self.assertEqual(self.seen(self.a, "rev-parse", "refs/stash"), self.seen(self.b, "rev-parse", "refs/stash"))
        self.assertFalse(os.path.exists(os.path.join(self.a, "deep")))
        self.both("stash", "pop", "-q")
        self.same("after pop -u")
        self.assertTrue(os.path.exists(os.path.join(self.a, "deep/dir/note.txt")))

    def test_stack_order_drop_and_clear(self):
        for i in range(3):
            self.put("a.txt", f"version {i}\n")
            self.tick()
            self.both("stash", "push", "-m", f"stash number {i}")
        self.same()
        self.assertEqual(self.seen(self.a, "stash", "list").splitlines()[0], "stash@{0}: On main: stash number 2")
        self.both("stash", "drop", "stash@{1}")
        self.same("after dropping the middle one")
        self.assertEqual(self.seen(self.a, "stash", "list").count("\n"), 2)
        self.both("stash", "pop", "-q")
        self.assertEqual(self.slurp(os.path.join(self.a, "a.txt")), "version 2\n")
        self.same("after pop")
        self.both("stash", "clear")
        self.same("after clear")

    def test_nothing_to_stash(self):
        pa, pb = self.both("stash", "push")
        self.assertEqual(pa.stdout, pb.stdout)
        self.assertEqual(pa.returncode, pb.returncode)
        self.assertEqual(self.seen(self.a, "stash", "list"), "")

    def test_errors_without_stashes(self):
        for args in (("stash", "pop"), ("stash", "apply"), ("stash", "drop"), ("stash", "apply", "stash@{3}")):
            pa, pb = self.both(*args, check=False)
            self.assertNotEqual(pa.returncode, 0, args)
            self.assertNotEqual(pb.returncode, 0, args)

    def test_show_matches_git(self):
        self.put("a.txt", "a1\nCHANGED\na3\nadded line\n")
        self.put("b.txt", "b\nmore b\n")
        self.tick()
        self.both("stash", "push")
        pa, pb = self.both("stash", "show")
        self.assertEqual(pa.stdout, pb.stdout)
        pa, pb = self.both("stash", "show", "-p")
        self.assertEqual(pa.stdout, pb.stdout)

    def test_conflicting_apply_keeps_the_stash(self):
        self.put("a.txt", "a1\nSTASHED\na3\n")
        self.tick()
        self.both("stash", "push")
        self.commit("a.txt", "a1\nCOMMITTED\na3\n", "conflicting edit")
        pa, pb = self.both("stash", "pop", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), self.seen(self.b, "status", "--porcelain"))
        self.same("after conflict")                         # the stash is still listed
        self.assertIn("<<<<<<<", self.slurp(os.path.join(self.a, "a.txt")))

    def test_apply_refuses_to_overwrite_local_changes(self):
        self.put("a.txt", "a1\nSTASHED\na3\n")
        self.tick()
        self.both("stash", "push")
        self.put("a.txt", "a1\nlocal work\na3\n")
        pa, pb = self.both("stash", "apply", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)
        self.assertEqual(self.slurp(os.path.join(self.a, "a.txt")), "a1\nlocal work\na3\n")

    def test_untracked_file_in_the_way_of_a_restore(self):
        self.put("x.txt", "x\n")
        self.tick()
        self.both("stash", "push", "-u")
        self.put("x.txt", "something else now\n")
        pa, pb = self.both("stash", "apply", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)
        self.assertEqual(self.slurp(os.path.join(self.a, "x.txt")), "something else now\n")

    def test_stash_on_a_detached_head(self):
        self.both("switch", "--detach", "HEAD~1")
        self.put("a.txt", "detached edit\n")
        self.tick()
        self.both("stash", "push")
        self.same()
        self.assertIn("(no branch)", self.seen(self.a, "stash", "list"))

    def test_real_git_can_read_and_pop_a_stash_made_by_codehunter(self):
        self.make_mess()
        self.tick()
        self.pg("stash", "push", cwd=self.a)
        self.assertEqual(self.git_out("stash", "list", cwd=self.a), "stash@{0}: WIP on main: "
                         + self.git_out("log", "-1", "--format=%h %s", cwd=self.a))
        self.git("stash", "pop", "-q", cwd=self.a)
        self.git("stash", "push", "-q", cwd=self.b) if False else None
        self.assertIn(" M a.txt", self.git_out("status", "--porcelain", cwd=self.a))
        self.assertEqual(self.git_out("stash", "list", cwd=self.a), "")
        self.assertFsckClean(cwd=self.a)

    def test_codehunter_can_pop_a_stash_made_by_real_git(self):
        self.make_mess()
        self.tick()
        self.git("stash", "push", "-q", cwd=self.b)
        self.pg("stash", "pop", "-q", cwd=self.b)
        self.assertIn(" M a.txt", self.git_out("status", "--porcelain", cwd=self.b))
        self.assertIn("A  new.txt", self.git_out("status", "--porcelain", cwd=self.b))
        self.assertEqual(self.git_out("stash", "list", cwd=self.b), "")
        self.assertFsckClean(cwd=self.b)
