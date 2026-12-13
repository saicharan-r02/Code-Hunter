"""blame: every line must be attributed to the same commit real git chooses."""

import re

from helpers import Twin


def per_line_commits(git_output: str) -> list[str]:
    """Commit id of each line from `git blame --line-porcelain` (header lines start with a 40-hex id)."""
    return [m.group(1) for m in re.finditer(r"(?m)^([0-9a-f]{40}) \d+ \d+", git_output)]


class BlameTests(Twin):
    def check(self, path="f.txt", *flags):
        mine = self.pg_out("blame", *flags, path, cwd=self.a)
        theirs = self.git_out("blame", *flags, path, cwd=self.b)
        self.assertEqual(mine, theirs, f"blame {' '.join(flags)} {path}")

    def lines_blamed_like_git(self, path="f.txt"):
        """Compare per-line commit ids, independent of output layout, via the abbreviated ids we print."""
        ours = [l.split(" ", 1)[0].lstrip("^") for l in self.pg_out("blame", path, cwd=self.a).splitlines()]
        theirs = per_line_commits(self.git_out("blame", "--line-porcelain", path, cwd=self.b))
        self.assertEqual(len(ours), len(theirs))
        for short, full in zip(ours, theirs):
            self.assertTrue(full.startswith(short), f"{short} vs {full}")

    def test_lines_added_over_time(self):
        self.commit("f.txt", "one\n", "c1", author="Ann Lee")
        self.commit("f.txt", "one\ntwo\n", "c2", author="Bob Roe")
        self.commit("f.txt", "one\ntwo\nthree\n", "c3", author="Cy Dee")
        self.check()
        self.lines_blamed_like_git()

    def test_edited_and_deleted_lines(self):
        self.commit("f.txt", "alpha\nbeta\ngamma\ndelta\nepsilon\n", "c1", author="Ann Lee")
        self.commit("f.txt", "alpha\nBETA\ngamma\ndelta\nepsilon\n", "c2", author="Bob Roe")
        self.commit("f.txt", "alpha\nBETA\ndelta\nepsilon\nzeta\n", "c3", author="Cy Dee")
        self.check()
        self.lines_blamed_like_git()

    def test_lines_inserted_in_the_middle(self):
        self.commit("f.txt", "a1\na2\na3\na4\n", "c1", author="Ann Lee")
        self.commit("f.txt", "a1\na2\nNEW-1\nNEW-2\na3\na4\n", "c2", author="Bob Roe")
        self.commit("f.txt", "top\na1\na2\nNEW-1\nNEW-2\na3\na4\n", "c3", author="Cy Dee")
        self.check()

    def test_blame_at_an_older_revision(self):
        self.commit("f.txt", "x\ny\n", "c1", author="Ann Lee")
        self.commit("f.txt", "x\ny\nz\n", "c2", author="Bob Roe")
        mine = self.pg_out("blame", "HEAD~1", "f.txt", cwd=self.a)
        theirs = self.git_out("blame", "HEAD~1", "f.txt", cwd=self.b)
        self.assertEqual(mine, theirs)
        self.assertEqual(mine.count("\n"), 2)

    def test_line_range(self):
        self.commit("f.txt", "".join(f"line {i}\n" for i in range(1, 13)), "c1", author="Ann Lee")
        self.commit("f.txt", "".join(f"line {i}\n" for i in range(1, 6)) + "CHANGED\n"
                    + "".join(f"line {i}\n" for i in range(7, 13)), "c2", author="Bob Roe")
        mine = self.pg_out("blame", "-L", "5,8", "f.txt", cwd=self.a)
        theirs = self.git_out("blame", "-L", "5,8", "f.txt", cwd=self.b)
        self.assertEqual(mine, theirs)

    def test_through_a_merge(self):
        self.commit("f.txt", "base1\nbase2\nbase3\n", "base", author="Ann Lee")
        self.both("switch", "-c", "topic")
        self.commit("f.txt", "base1\nbase2\nbase3\ntopic line\n", "topic edit", author="Bob Roe")
        self.both("switch", "main")
        self.commit("f.txt", "main line\nbase1\nbase2\nbase3\n", "main edit", author="Cy Dee")
        self.tick()
        self.both("merge", "-m", "merge topic", "topic")
        self.check()
        self.lines_blamed_like_git()

    def test_merge_conflict_resolution_is_blamed_on_the_merge(self):
        self.commit("f.txt", "one\ntwo\nthree\n", "base", author="Ann Lee")
        self.both("switch", "-c", "topic")
        self.commit("f.txt", "one\nTOPIC\nthree\n", "topic", author="Bob Roe")
        self.both("switch", "main")
        self.commit("f.txt", "one\nMAIN\nthree\n", "main", author="Cy Dee")
        self.both("merge", "topic", check=False)
        self.put("f.txt", "one\nRESOLVED\nthree\n")
        self.both("add", "f.txt")
        self.tick()
        self.both("commit", "-qm", "resolve")
        self.check()

    def test_file_without_trailing_newline_and_unicode(self):
        self.commit("f.txt", "héllo wörld\nlast line no newline", "c1", author="Ann Lee")
        self.check()

    def test_errors(self):
        self.commit("f.txt", "x\n", "c1")
        pa, pb = self.pg("blame", "missing.txt", cwd=self.a, check=False), self.git("blame", "missing.txt", cwd=self.b, check=False)
        self.assertNotEqual(pa.returncode, 0)
        self.assertNotEqual(pb.returncode, 0)

    def test_boundary_marker_only_for_the_root_commit(self):
        self.commit("f.txt", "root line\n", "root", author="Ann Lee")
        self.commit("f.txt", "root line\nlater line\n", "later", author="Bob Roe")
        lines = self.pg_out("blame", "f.txt", cwd=self.a).splitlines()
        self.assertTrue(lines[0].startswith("^"))
        self.assertFalse(lines[1].startswith("^"))
