"""log --author / --grep / --since / --until / --merges / --no-merges, compared with real git."""

from helpers import Twin


class LogFilterTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit("a.txt", "1\n", "feat: add login", author="Ada Lovelace")
        self.commit("b.txt", "2\n", "fix: crash on EMPTY input", author="Grace Hopper")
        self.commit("c.txt", "3\n", "docs: explain login flow", author="Ada Lovelace")
        self.commit("d.txt", "4\n", "chore: bump deps (fixes #12)", author="Linus T")
        self.commit("e.txt", "5\n", "feat: add logout", author="grace.hopper")
        self.times = [int(t) for t in self.seen(self.a, "log", "--format=%ct").split()][::-1]

    def same(self, *args):
        mine, theirs = self.seen(self.a, "log", "--format=%H %an %s", *args), self.seen(self.b, "log", "--format=%H %an %s", *args)
        self.assertEqual(mine, theirs, " ".join(args))
        return mine.splitlines()

    def test_author_matches_name_or_email_as_a_regex(self):
        self.assertEqual(len(self.same("--author=Ada")), 2)
        self.assertEqual(len(self.same("--author=hopper")), 2)               # name "Grace Hopper" + email grace.hopper@
        self.assertEqual(len(self.same("--author=^Linus")), 1)
        self.assertEqual(len(self.same("--author=nobody")), 0)

    def test_several_authors_are_alternatives(self):
        self.assertEqual(len(self.same("--author=Ada", "--author=Linus")), 3)

    def test_grep_searches_the_message(self):
        self.assertEqual(len(self.same("--grep=login")), 2)
        self.assertEqual(len(self.same("--grep=^feat:")), 2)
        self.assertEqual(len(self.same("--grep=fix")), 2)                    # "fix:" and "fixes"
        self.assertEqual(len(self.same("--grep=EMPTY")), 1)

    def test_ignore_case(self):
        self.assertEqual(len(self.same("--grep=empty")), 0)
        self.assertEqual(len(self.same("-i", "--grep=empty")), 1)
        self.assertEqual(len(self.same("-i", "--author=ADA")), 2)

    def test_several_greps_are_alternatives(self):
        self.assertEqual(len(self.same("--grep=logout", "--grep=EMPTY")), 2)

    def test_author_and_grep_must_both_match(self):
        self.assertEqual(len(self.same("--author=Ada", "--grep=docs")), 1)
        self.assertEqual(len(self.same("--author=Linus", "--grep=login")), 0)

    def test_max_count_counts_matching_commits_only(self):
        lines = self.same("--author=Ada", "-n", "1")
        self.assertEqual(len(lines), 1)
        self.assertIn("docs: explain login flow", lines[0])                 # the newest *matching* one, not the newest overall
        self.assertEqual(len(self.same("--grep=feat", "-n", "5")), 2)

    def test_since_and_until_with_exact_moments(self):
        for n in range(len(self.times)):
            t = self.times[n]
            for flag in ("--since", "--until"):
                with self.subTest(flag=flag, n=n):
                    self.same(f"{flag}=@{t}")
                    self.same(f"{flag}=@{t - 1}")
                    self.same(f"{flag}=@{t + 1}")
        self.same(f"--since=@{self.times[1]}", f"--until=@{self.times[3]}")

    def test_since_and_until_with_a_calendar_time(self):
        self.same("--since=2023-11-15 02:00:00 +0000")
        self.same("--until=2023-11-15 02:00:00 +0000")
        self.same("--after=2023-11-15 02:00:00 +0000", "--before=2023-11-15 04:00:00 +0000")

    def test_relative_dates_work(self):
        self.env["CODEHUNTER_NOW"] = str(self.times[-1] + 3 * 86400)
        mine = self.seen(self.a, "log", "--format=%s", "--since=2 days ago")
        self.assertEqual(mine, "")
        mine = self.seen(self.a, "log", "--format=%s", "--since=4 days ago")
        self.assertEqual(len(mine.splitlines()), 5)

    def test_merges_and_no_merges(self):
        self.both("switch", "-c", "side")
        self.commit("s.txt", "s\n", "side work")
        self.both("switch", "main")
        self.commit("m.txt", "m\n", "main work")
        self.tick()
        self.both("merge", "-m", "join side", "side")
        self.assertEqual(len(self.same("--merges")), 1)
        self.assertEqual(len(self.same("--no-merges")), 7)           # 5 + side + main work (8 commits in all)
        self.same("--no-merges", "--grep=work")

    def test_bad_pattern_is_reported(self):
        proc = self.pg("log", "--grep=(", cwd=self.a, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("regular expression", proc.stderr.decode())

    def test_oneline_still_works_with_filters(self):
        mine = self.seen(self.a, "log", "--oneline", "--author=Ada")
        theirs = self.seen(self.b, "log", "--oneline", "--author=Ada")
        self.assertEqual(mine.split(" ", 1)[1:], theirs.split(" ", 1)[1:])
