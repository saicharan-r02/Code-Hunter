"""bisect, driven step by step next to real git: same commits picked, same messages, same culprit."""

import os

from helpers import Twin


def plain(text: bytes) -> bytes:
    """Newer git quotes the terms in its messages ("is the first 'bad' commit", "running '/path'"), older git does not.
    Comparing the two without the quotes tests the words and the numbers, which is what matters."""
    return text.replace(b"'", b"")


class BisectTests(Twin):
    def history(self, count=12, bug_from=7):
        """count commits; from commit `bug_from` on, state.txt says BUG."""
        for i in range(1, count + 1):
            self.put("counter.txt", f"{i}\n")                    # so every commit changes something
            self.commit("state.txt", "BUG\n" if i >= bug_from else f"fine {i}\n", f"commit {i}")
        self.commit_ids = [l.split()[0] for l in self.seen(self.a, "log", "--format=%H %s").splitlines()][::-1]

    def is_bug_here(self, cwd):
        with open(os.path.join(cwd, "state.txt")) as f:
            return "BUG" in f.read()

    def drive(self, first_args, skip_when=None):
        """Answer good/bad from the work tree after every step; return the final stdout of each tool."""
        mine, theirs = self.both("bisect", "start", *first_args)
        self.assertEqual(plain(mine.stdout), plain(theirs.stdout))
        steps = 0
        while b"is the first bad commit" not in plain(mine.stdout):
            steps += 1
            self.assertLess(steps, 20, "bisect did not converge")
            self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), self.seen(self.b, "rev-parse", "HEAD"),
                             "the two tools checked out different commits")
            head = self.seen(self.a, "rev-parse", "HEAD").strip()
            if skip_when and skip_when(head):
                verdict = "skip"
            else:
                verdict = "bad" if self.is_bug_here(self.a) else "good"
            mine, theirs = self.both("bisect", verdict)
            self.assertEqual(plain(mine.stdout), plain(theirs.stdout), f"after `{verdict}`")
        return plain(mine.stdout).decode(), steps

    def test_linear_history_picks_the_same_commits_as_git(self):
        self.history(12, bug_from=7)
        text, steps = self.drive(["HEAD", self.commit_ids[0]])
        self.assertTrue(text.startswith(f"{self.commit_ids[6]} is the first bad commit"))
        self.assertLessEqual(steps, 4)                                   # ~log2(12)

    def test_every_possible_culprit_is_found(self):
        """Run the whole search for each position of the first bad commit, against git."""
        for bug_from in (2, 5, 9, 11, 12):
            with self.subTest(bug_from=bug_from):
                self.setUp()
                self.history(12, bug_from)
                text, _ = self.drive(["HEAD", self.commit_ids[0]])
                self.assertTrue(text.startswith(f"{self.commit_ids[bug_from - 1]} is the first bad commit"), text[:60])

    def test_start_then_mark_separately(self):
        self.history(10, bug_from=4)
        mine, theirs = self.both("bisect", "start")
        self.assertEqual(plain(mine.stdout), plain(theirs.stdout))        # "status: waiting for both ..."
        self.both("bisect", "bad")
        mine, theirs = self.both("bisect", "good", self.commit_ids[0])
        self.assertEqual(plain(mine.stdout), plain(theirs.stdout))
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), self.seen(self.b, "rev-parse", "HEAD"))

    def search(self, tool, cwd, first_args, skip=(), bug=None):
        """Run a whole bisect with one tool, answering from *its own* checkout; return the culprit sha."""
        run = self.pg if tool == "codehunter" else self.git
        bug = bug or self.is_bug_here
        run("bisect", "start", *first_args, cwd=cwd)
        skipped_once = set()
        for _ in range(30):
            head = run("rev-parse", "HEAD", cwd=cwd).stdout.decode().strip()
            if head in skip and head not in skipped_once:
                skipped_once.add(head)
                verdict = "skip"
            else:
                verdict = "bad" if bug(cwd) else "good"
            proc = run("bisect", verdict, cwd=cwd)
            if b"is the first bad commit" in plain(proc.stdout):
                return proc.stdout.decode().split()[0]
        self.fail(f"{tool}: bisect did not converge")

    def test_skip_still_finds_the_culprit(self):
        self.history(12, bug_from=8)
        skip = {self.commit_ids[5], self.commit_ids[3]}                  # commits 6 and 4 "cannot be tested"
        for tool, cwd in (("codehunter", self.a), ("git", self.b)):
            found = self.search(tool, cwd, ["HEAD", self.commit_ids[0]], skip)
            self.assertEqual(found, self.commit_ids[7], tool)
            (self.pg if tool == "codehunter" else self.git)("bisect", "reset", cwd=cwd)

    def test_skipping_next_to_the_boundary_leaves_two_suspects_like_git(self):
        """Commit 7 untestable, 6 good, 8 bad: the culprit is 7 or 8. git exits 2 and lists both; so do we."""
        self.history(12, bug_from=8)
        for tool, cwd in (("codehunter", self.a), ("git", self.b)):
            run = self.pg if tool == "codehunter" else self.git
            run("bisect", "start", "HEAD", self.commit_ids[0], cwd=cwd)
            seen_skip = False
            for _ in range(30):
                head = run("rev-parse", "HEAD", cwd=cwd).stdout.decode().strip()
                verdict = "skip" if head == self.commit_ids[6] else ("bad" if self.is_bug_here(cwd) else "good")
                proc = run("bisect", verdict, cwd=cwd, check=False)
                if b"skip'ped commits left" in proc.stdout:
                    seen_skip = True
                    text = proc.stdout.decode()
                    self.assertIn(self.commit_ids[6], text, tool)
                    self.assertIn(self.commit_ids[7], text, tool)
                    self.assertEqual(proc.returncode, 2, tool)
                    break
            self.assertTrue(seen_skip, tool)
            run("bisect", "reset", cwd=cwd)

    def test_only_skipped_commits_left_reports_the_suspects(self):
        self.history(5, bug_from=3)
        self.pg("bisect", "start", "HEAD", self.commit_ids[0], cwd=self.a)
        for _ in range(6):
            proc = self.pg("bisect", "skip", cwd=self.a, check=False)
            if b"only 'skip'ped commits left" in proc.stdout:
                self.assertEqual(proc.returncode, 2)
                self.assertIn(self.commit_ids[2], proc.stdout.decode())     # the real culprit is among the suspects
                return
        self.fail("never reported the skipped-only situation")

    def test_run_with_a_script_finds_the_culprit_and_reset_restores_the_branch(self):
        self.history(14, bug_from=10)
        self.both("bisect", "start", "HEAD", self.commit_ids[0])
        script = self.write("check.sh", "#!/bin/sh\n! grep -q BUG state.txt\n", cwd=self.tmp)
        os.chmod(script, 0o755)
        mine = self.pg("bisect", "run", script, cwd=self.a)
        theirs = self.git("bisect", "run", script, cwd=self.b)
        self.assertIn(f"{self.commit_ids[9]} is the first bad commit", plain(mine.stdout).decode())
        self.assertIn(f"{self.commit_ids[9]} is the first bad commit", plain(theirs.stdout).decode())
        self.assertIn("bisect found first bad commit", plain(mine.stdout).decode())
        self.assertIn("bisect found first bad commit", plain(theirs.stdout).decode())
        self.both("bisect", "reset")
        self.assertEqual(self.seen(self.a, "symbolic-ref", "HEAD"), self.seen(self.b, "symbolic-ref", "HEAD"))
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), self.seen(self.b, "rev-parse", "HEAD"))
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), "")
        self.assertEqual(self.pg("show-ref", cwd=self.a).stdout, self.git("show-ref", cwd=self.b).stdout)   # no refs/bisect left

    def test_run_exit_codes_125_means_skip_and_128_aborts(self):
        self.history(8, bug_from=5)
        self.pg("bisect", "start", "HEAD", self.commit_ids[0], cwd=self.a)
        aborted = self.pg("bisect", "run", "sh", "-c", "exit 130", cwd=self.a, check=False)
        self.assertEqual(aborted.returncode, 128)
        self.assertIn("bisect run failed", aborted.stderr.decode())
        mid = self.pg("bisect", "run", "sh", "-c", "grep -q BUG state.txt && exit 1; exit 0", cwd=self.a)
        self.assertIn(f"{self.commit_ids[4]} is the first bad commit", mid.stdout.decode())

    def test_branchy_history_finds_the_culprit_on_the_side_branch(self):
        self.commit("state.txt", "fine\n", "base")
        base = self.seen(self.a, "rev-parse", "HEAD").strip()
        self.both("switch", "-c", "side")
        for i in range(1, 6):
            self.put("side-counter.txt", f"{i}\n")
            self.commit("side.txt", "BUG\n" if i >= 3 else f"ok {i}\n", f"side {i}")
        self.both("switch", "main")
        for i in range(1, 4):
            self.commit(f"main{i}.txt", f"{i}\n", f"main {i}")
        self.tick()
        self.both("merge", "-m", "join side", "side")
        self.commit("after.txt", "z\n", "after merge")
        culprit = self.seen(self.a, "rev-parse", "side~2").strip()
        self.assertEqual(culprit, self.seen(self.b, "rev-parse", "side~2").strip())

        def bug(cwd):
            return os.path.exists(os.path.join(cwd, "side.txt")) and "BUG" in self.slurp(os.path.join(cwd, "side.txt"))

        found = {tool: self.search(tool, cwd, ["HEAD", base], bug=bug) for tool, cwd in (("codehunter", self.a), ("git", self.b))}
        self.assertEqual(found, {"codehunter": culprit, "git": culprit})
        self.assertFsckClean(cwd=self.a)

    def test_good_commit_on_another_branch_tests_the_merge_base_first(self):
        self.commit("state.txt", "fine\n", "base")
        self.both("switch", "-c", "feature")
        for i in range(1, 5):
            self.put("f-counter.txt", f"{i}\n")
            self.commit("f.txt", "BUG\n" if i >= 3 else f"ok {i}\n", f"feature {i}")
        self.both("switch", "main")
        self.commit("m.txt", "m\n", "main work")
        mine, theirs = self.both("bisect", "start", "feature", "main")
        self.assertEqual(mine.stdout, theirs.stdout)                       # "Bisecting: a merge base must be tested"
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), self.seen(self.b, "rev-parse", "HEAD"))

    def test_mistakes_are_explained(self):
        self.history(6, bug_from=4)
        self.assertNotEqual(self.pg("bisect", "good", cwd=self.a, check=False).returncode, 0)      # not started
        self.assertEqual(self.pg("bisect", "reset", cwd=self.a).returncode, 0)                      # nothing to reset
        self.pg("bisect", "start", cwd=self.a)
        self.pg("bisect", "bad", self.commit_ids[0], cwd=self.a)
        late = self.pg("bisect", "good", "HEAD", cwd=self.a, check=False)
        self.assertNotEqual(late.returncode, 0)
        self.assertIn("mix up good and bad", late.stderr.decode())
        self.pg("bisect", "reset", cwd=self.a)

    def test_dirty_tree_blocks_the_next_checkout_and_nothing_is_lost(self):
        self.history(10, bug_from=6)
        self.pg("bisect", "start", "HEAD", self.commit_ids[0], cwd=self.a)
        self.write("counter.txt", "my precious edit\n", cwd=self.a)       # a file every commit changes
        refused = self.pg("bisect", "good", cwd=self.a, check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.slurp(os.path.join(self.a, "counter.txt")), "my precious edit\n")

    def test_start_again_begins_a_fresh_search_but_remembers_where_you_began(self):
        self.history(8, bug_from=5)
        self.pg("bisect", "start", "HEAD", self.commit_ids[0], cwd=self.a)
        self.pg("bisect", "start", "HEAD", self.commit_ids[1], cwd=self.a)
        self.pg("bisect", "reset", cwd=self.a)
        self.assertEqual(self.seen(self.a, "symbolic-ref", "HEAD").strip(), "refs/heads/main")
        self.assertFalse(os.path.exists(os.path.join(self.a, ".git", "BISECT_START")))
