"""mv, clean, shortlog, describe and grep, compared with real git on identical repositories."""

import os

from helpers import Twin


def tree_listing(path):
    """Every file under path (except .git) with its content, for comparing work trees."""
    found = {}
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in files:
            full = os.path.join(root, name)
            with open(full, "rb") as f:
                found[os.path.relpath(full, path)] = f.read()
        if not dirs and not files and root != path:
            found[os.path.relpath(root, path) + "/"] = b"<empty dir>"
    return found


class MvTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit("a.txt", "alpha\n", "add a")
        self.commit("docs/guide.txt", "guide\n", "add guide")
        self.commit("docs/deep/more.txt", "more\n", "add more")

    def assertSameIndexAndTree(self):
        self.assertEqual(self.seen(self.a, "ls-files", "-s"), self.seen(self.b, "ls-files", "-s"))
        self.assertEqual(tree_listing(self.a), tree_listing(self.b))
        self.assertEqual(self.seen(self.a, "write-tree"), self.seen(self.b, "write-tree"))

    def test_rename_a_file(self):
        self.both("mv", "a.txt", "b.txt")
        self.assertSameIndexAndTree()
        self.tick()
        self.both("commit", "-qm", "rename")
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), self.seen(self.b, "rev-parse", "HEAD"))

    def test_move_into_an_existing_directory_and_several_at_once(self):
        self.commit("c.txt", "c\n", "add c")
        self.both("mv", "a.txt", "c.txt", "docs")
        self.assertSameIndexAndTree()

    def test_move_a_whole_directory(self):
        self.both("mv", "docs", "manual")
        self.assertSameIndexAndTree()
        self.assertFalse(os.path.exists(os.path.join(self.a, "docs")))

    def test_unstaged_edits_travel_with_the_file_and_stay_unstaged(self):
        self.put("a.txt", "alpha edited\n")
        self.both("mv", "a.txt", "z.txt")
        self.assertSameIndexAndTree()
        # (codehunter has no rename detection, so it reports "AM z.txt" where git says "RM": the second
        # column, the unstaged edit, is what must survive the move)
        self.assertRegex(self.seen(self.a, "status", "--porcelain"), r"(?m)^.M z\.txt$")
        self.assertEqual(self.slurp(os.path.join(self.a, "z.txt")), "alpha edited\n")

    def test_errors_match_git(self):
        for args in (("mv", "missing.txt", "x.txt"), ("mv", "a.txt", "docs/guide.txt"),
                     ("mv", "a.txt", "docs/deep/more.txt")):
            pa, pb = self.both(*args, check=False)
            self.assertNotEqual(pa.returncode, 0, args)
            self.assertNotEqual(pb.returncode, 0, args)
        self.assertSameIndexAndTree()                         # nothing was touched by the failures

    def test_force_overwrites_an_existing_destination(self):
        self.both("mv", "-f", "a.txt", "docs/guide.txt")
        self.assertSameIndexAndTree()

    def test_dry_run_changes_nothing(self):
        before = tree_listing(self.a)
        self.pg("mv", "-n", "a.txt", "b.txt", cwd=self.a)
        self.assertEqual(tree_listing(self.a), before)
        self.assertIn("a.txt", self.seen(self.a, "ls-files"))

    def test_cannot_escape_the_repository(self):
        proc = self.pg("mv", "a.txt", "../outside.txt", cwd=self.a, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(self.a, "a.txt")))


class CleanTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit(".gitignore", "*.log\nbuild/\n", "ignore")
        self.commit("tracked.txt", "t\n", "tracked")
        self.put("junk.txt", "j\n")
        self.put("scratch/one.txt", "1\n")
        self.put("scratch/two.txt", "2\n")
        self.put("debug.log", "ignored\n")
        self.put("build/out.bin", "ignored dir\n")
        self.put("docs/new.md", "untracked inside a new dir\n")

    def test_dry_run_output_matches_git_for_every_flag_combination(self):
        for flags in (["-n"], ["-nd"], ["-nx"], ["-ndx"]):
            pa, pb = self.both("clean", *flags)
            self.assertEqual(pa.stdout, pb.stdout, flags)

    def test_refuses_without_force(self):
        pa, pb = self.both("clean", check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(self.a, "junk.txt")))

    def test_force_removes_the_same_files_as_git(self):
        pa, pb = self.both("clean", "-f")
        self.assertEqual(pa.stdout, pb.stdout)
        self.assertEqual(tree_listing(self.a), tree_listing(self.b))
        self.assertTrue(os.path.exists(os.path.join(self.a, "scratch/one.txt")))     # dirs need -d

    def test_force_with_directories(self):
        self.both("clean", "-fd")
        self.assertEqual(tree_listing(self.a), tree_listing(self.b))
        self.assertTrue(os.path.exists(os.path.join(self.a, "debug.log")))            # ignored: needs -x
        self.assertTrue(os.path.exists(os.path.join(self.a, "tracked.txt")))

    def test_force_with_everything_including_ignored(self):
        self.both("clean", "-fdx")
        self.assertEqual(tree_listing(self.a), tree_listing(self.b))
        self.assertFalse(os.path.exists(os.path.join(self.a, "debug.log")))

    def test_path_limits_what_is_cleaned(self):
        self.both("clean", "-fd", "scratch")
        self.assertEqual(tree_listing(self.a), tree_listing(self.b))
        self.assertTrue(os.path.exists(os.path.join(self.a, "junk.txt")))

    def test_tracked_files_are_never_touched(self):
        self.put("tracked.txt", "locally modified\n")
        self.both("clean", "-fdx")
        self.assertEqual(self.slurp(os.path.join(self.a, "tracked.txt")), "locally modified\n")


class ShortlogTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit("a", "1\n", "first by ann", author="Ann Lee")
        self.commit("b", "2\n", "second by bob", author="Bob Roe")
        self.commit("c", "3\n", "third by ann", author="Ann Lee")
        self.commit("d", "4\n", "fourth by ann", author="Ann Lee")
        self.commit("e", "5\n", "fifth by cy", author="Cy Dee")

    def check(self, *flags):
        # always name the revision: with no argument real git would wait for input on stdin
        mine = self.pg_out("shortlog", *flags, "HEAD", cwd=self.a)
        theirs = self.git_out("shortlog", *flags, "HEAD", cwd=self.b)
        self.assertEqual(mine, theirs, " ".join(flags))

    def test_default_listing(self):
        self.check()

    def test_summary_alphabetical(self):
        self.check("-s")

    def test_summary_busiest_first(self):
        self.check("-s", "-n")

    def test_with_emails(self):
        self.check("-s", "-n", "-e")
        self.check("-e")

    def test_defaults_to_head_without_reading_stdin(self):
        self.assertEqual(self.pg_out("shortlog", "-s", "-n", cwd=self.a), self.pg_out("shortlog", "-s", "-n", "HEAD", cwd=self.a))


class DescribeTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit("a", "1\n", "one")
        self.both("tag", "-m", "release one", "v1.0")
        self.commit("b", "2\n", "two")
        self.commit("c", "3\n", "three")

    def check(self, *args, ok=True):
        pa, pb = self.both("describe", *args, check=False)
        self.assertEqual(pa.returncode == 0, pb.returncode == 0, args)
        if pb.returncode == 0:
            self.assertEqual(pa.stdout, pb.stdout, " ".join(args))

    def test_commits_after_a_tag(self):
        self.check()
        self.assertEqual(self.pg_out("describe", cwd=self.a).split("-")[:2], ["v1.0", "2"])

    def test_exactly_on_a_tag_and_long_form(self):
        self.check("v1.0")
        self.check("--long", "v1.0")

    def test_lightweight_tags_need_the_tags_flag(self):
        self.both("tag", "light")
        self.check()
        self.check("--tags")
        self.commit("d", "4\n", "four")
        self.check("--tags")

    def test_the_closest_of_several_tags_wins(self):
        self.both("tag", "-m", "second", "v2.0")
        self.commit("d", "4\n", "four")
        self.check()
        self.check("HEAD~1")
        self.check("HEAD~3")

    def test_abbrev_and_always(self):
        self.check("--abbrev=10")
        self.check("--abbrev=4")
        for args in (("--always", "HEAD"),):
            self.check(*args)

    def test_no_tags_is_an_error_unless_always(self):
        self.both("tag", "-d", "v1.0")
        self.check()
        self.check("--always")

    def test_dirty_suffix(self):
        self.put("a", "changed\n")
        self.check("--dirty")
        self.check("--long", "--dirty")

    def test_history_with_a_merge(self):
        self.both("switch", "-c", "side", "HEAD~1")
        self.commit("s", "side\n", "side work")
        self.both("switch", "main")
        self.tick()
        self.both("merge", "--no-ff", "-m", "merge side", "side")
        self.commit("e", "5\n", "after merge")
        self.check()
        self.check("HEAD~1")


class GrepTests(Twin):
    def setUp(self):
        super().setUp()
        self.commit("src/app.py", "import os\n\ndef Main():\n    print('hello world')\n    return 42\n", "app")
        self.commit("src/util.py", "def helper():\n    # TODO tidy this\n    return 'Hello'\n", "util")
        self.commit("README.md", "hello there\nHELLO again\nnothing here\n", "readme")
        self.commit("words.txt", "othello\nhello_x\nsay hello!\nshellos\n", "substrings that are not words")
        self.write("data.bin", b"hello\x00binary", cwd=self.a)
        self.write("data.bin", b"hello\x00binary", cwd=self.b)
        self.both("add", ".")
        self.tick()
        self.both("commit", "-qm", "binary")

    def check(self, pg_args, git_args=None, rc=None):
        pa = self.pg("grep", *pg_args, cwd=self.a, check=False)
        pb = self.git("grep", *(git_args or pg_args), cwd=self.b, check=False)
        self.assertEqual(pa.stdout, pb.stdout, " ".join(pg_args))
        self.assertEqual(pa.returncode, pb.returncode, " ".join(pg_args))

    def test_plain_search_and_line_numbers(self):
        self.check(["hello"])
        self.check(["-n", "hello"])

    def test_case_insensitive_and_word(self):
        self.check(["-i", "hello"])
        self.check(["-n", "-w", "hello"])
        self.check(["-niw", "hello"])

    def test_word_matching_skips_substrings(self):
        self.check(["-nw", "hello", "--", "words.txt"], ["-nw", "hello", "--", "words.txt"])
        out = self.pg_out("grep", "-nw", "hello", "--", "words.txt", cwd=self.a)
        self.assertEqual(out, "words.txt:3:say hello!\n")

    def test_counts_and_file_names(self):
        self.check(["-c", "hello"])
        self.check(["-l", "hello"])
        self.check(["-ic", "hello"])

    def test_invert(self):
        self.check(["-v", "-n", "hello", "--", "README.md"], ["-v", "-n", "hello", "--", "README.md"])

    def test_regex_with_extended_syntax(self):
        self.check(["-n", "def (Main|helper)"], ["-nE", "def (Main|helper)"])
        self.check(["-n", r"return [0-9]+"], ["-nE", r"return [0-9]+"])

    def test_fixed_strings_do_not_interpret_regex_characters(self):
        self.check(["-nF", "print('hello world')"])
        self.check(["-F", "a.b"])                                  # no match; '.' must not be a wildcard

    def test_no_match_exits_1_with_no_output(self):
        pa = self.pg("grep", "zzzz-nothing", cwd=self.a, check=False)
        self.assertEqual(pa.returncode, 1)
        self.assertEqual(pa.stdout, b"")

    def test_limited_to_paths(self):
        self.check(["-n", "hello", "--", "src"], ["-n", "hello", "--", "src"])

    def test_searching_a_revision_rather_than_the_work_tree(self):
        self.put("README.md", "changed on disk: hello\n")
        self.check(["-n", "hello", "HEAD", "--", "README.md"])
        self.check(["-n", "hello", "HEAD~1", "--", "src"])

    def test_cached_searches_the_index(self):
        self.put("README.md", "staged hello\n")
        self.both("add", "README.md")
        self.put("README.md", "unstaged goodbye\n")
        self.check(["--cached", "-n", "hello", "--", "README.md"])
        self.check(["-n", "hello", "--", "README.md"])

    def test_untracked_files_are_not_searched(self):
        self.put("untracked.txt", "hello from nowhere\n")
        self.check(["-l", "hello"])
