"""The review is part of the Git commands: `commit`, `status`, `show` and `log --reviews` report what CodeHunter finds."""

import os
import unittest

from helpers import GitTestCase

UNUSED = "import os\n\n\ndef f():\n    return 1\n\n\nprint(f())\n"
CLEAN = "def f():\n    return 1\n\n\nprint(f())\n"
UNUSED_VAR = "def g(rows):\n    leftover = 0\n    return len(rows)\n\n\nprint(g([]))\n"


class InlineReview(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.env.update({"CODEHUNTER_HOME": os.path.join(self.tmp, "ch"), "CODEHUNTER_DATABASE_URL": "",
                         "CODEHUNTER_LLM": "offline", "CODEHUNTER_EMBEDDINGS": "hash", "CODEHUNTER_REDIS_URL": "redis://127.0.0.1:9/0"})
        self.pg("config", "user.name", "T")
        self.pg("config", "user.email", "t@example.com")

    def commit(self, *flags, message="m"):
        self.tick()
        self.pg("add", ".")
        return self.pg_out("commit", *flags, "-m", message)

    # ------------------------------------------------------------------ commit
    def test_commit_reports_findings_in_the_files_it_changed(self):
        self.write("a.py", UNUSED)
        self.write("b.py", CLEAN)
        out = self.commit()
        self.assertIn("CodeHunter: 1 finding in the 2 files you changed", out)
        self.assertIn("a.py:1", out)
        self.assertIn("unused-import", out)
        self.assertNotIn("b.py:", out)
        self.assertIn("[main (root-commit)", out)                       # the ordinary Git output is still all there
        self.assertIn("create mode 100644 a.py", out)

    def test_only_the_files_a_commit_changes_are_checked(self):
        self.write("a.py", UNUSED)
        self.commit()
        self.write("b.py", UNUSED_VAR)
        out = self.commit(message="second")
        self.assertIn("in the 1 file you changed", out)
        self.assertIn("b.py:2", out)
        self.assertNotIn("a.py", out)                                   # a.py was not touched by this commit

    def test_a_clean_commit_and_a_commit_of_plain_text_print_nothing_extra(self):
        self.write("a.py", CLEAN)
        self.write("notes.txt", "hello\n")
        self.assertNotIn("CodeHunter", self.commit())

    def test_no_review_flag_quiet_flag_config_and_environment_switch_it_off(self):
        self.write("a.py", UNUSED)
        self.assertNotIn("CodeHunter", self.commit("--no-review"))
        self.write("a.py", UNUSED + "# edit 1\n")
        self.pg("add", ".")
        self.tick()
        self.assertEqual(self.pg_out("commit", "-q", "-m", "quiet"), "")
        self.pg("config", "codehunter.review", "off")
        self.write("a.py", UNUSED + "# edit 2\n")
        self.assertNotIn("CodeHunter", self.commit(message="config off"))
        self.pg("config", "codehunter.review", "on")
        self.env["CODEHUNTER_NO_REVIEW"] = "1"
        self.write("a.py", UNUSED + "# edit 3\n")
        self.assertNotIn("CodeHunter", self.commit(message="env off"))
        del self.env["CODEHUNTER_NO_REVIEW"]
        self.write("a.py", UNUSED + "# edit 4\n")
        self.assertIn("CodeHunter: 1 finding", self.commit(message="on again"))

    def test_noqa_comments_are_respected(self):
        self.write("a.py", "import os  # noqa\n\nprint(1)\n")
        self.assertNotIn("CodeHunter", self.commit())

    def test_a_file_that_does_not_parse_never_breaks_the_commit(self):
        self.write("broken.py", "def (:\n")
        out = self.commit()
        self.assertIn("[main (root-commit)", out)
        self.assertEqual(self.pg("log", "--oneline").returncode, 0)

    def test_many_findings_are_listed_briefly(self):
        for i in range(12):
            self.write(f"m{i}.py", f"import os{i}\n")
        out = self.commit()
        self.assertIn("CodeHunter: 12 findings", out)
        self.assertIn("... and 4 more", out)

    # ------------------------------------------------------------------ status
    def test_status_reports_findings_in_changed_and_new_files_only(self):
        self.write("a.py", CLEAN)
        self.commit()
        self.assertNotIn("CodeHunter", self.pg_out("status"))            # a clean tree prints exactly what git prints
        self.write("a.py", UNUSED)
        self.write("new.py", UNUSED_VAR)
        text = self.pg_out("status")
        self.assertIn("CodeHunter: 2 findings in the 2 files you are changing", text)
        self.assertIn("a.py:1", text)
        self.assertIn("new.py:2", text)
        self.assertLess(text.index("Untracked files"), text.index("CodeHunter:"))     # after the Git sections

    def test_short_status_is_untouched(self):
        self.write("a.py", UNUSED)
        self.assertEqual(self.pg_out("status", "-s"), "?? a.py\n")

    def test_a_deleted_file_is_not_analysed(self):
        self.write("a.py", UNUSED)
        self.commit()
        os.remove(os.path.join(self.work, "a.py"))
        self.assertNotIn("CodeHunter", self.pg_out("status"))

    # ------------------------------------------------------------------ show and log read stored reviews
    def test_show_and_log_use_the_review_when_there_is_one(self):
        self.write("a.py", UNUSED)
        self.write("b.py", UNUSED_VAR)
        self.commit("--no-review")
        self.assertNotIn("CodeHunter", self.pg_out("show"))                # never reviewed: show is plain Git
        self.assertNotIn("CodeHunter", self.pg_out("log", "--reviews"))
        self.pg("review", "--quiet")
        shown = self.pg_out("show")
        self.assertIn("CodeHunter review: 2 findings (", shown)
        self.assertIn("unused-import", shown)
        self.assertIn("unused-variable", shown)
        log = self.pg_out("log", "--reviews")
        self.assertIn("    CodeHunter: 2 findings", log)
        self.assertNotIn("CodeHunter", self.pg_out("log"))                  # only with --reviews
        self.assertIn("CodeHunter: 2 findings", self.pg_out("log", "--reviews", "--oneline"))

    def test_an_unreadable_memory_never_breaks_show_or_log(self):
        self.write("a.py", UNUSED)
        self.commit("--no-review")
        home = self.env["CODEHUNTER_HOME"]
        os.makedirs(home, exist_ok=True)
        with open(os.path.join(home, "codehunter.db"), "wb") as f:
            f.write(b"this is not a database")
        self.assertEqual(self.pg("show").returncode, 0)
        self.assertEqual(self.pg("log", "--reviews").returncode, 0)


if __name__ == "__main__":
    unittest.main()
