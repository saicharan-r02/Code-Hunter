"""`codehunter ...` as a user runs it, in a subprocess, against repositories made with codehunter itself."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

from helpers import GitTestCase

REPO_DIR = os.environ["CODEHUNTER_REPO_DIR"]       # helpers sets it: .git for the compat run, .hunt when asked

A = ("import os\n\n\ndef total(rows, tax):\n    unused_total = 0\n    subtotal = 0\n    for row in rows:\n        subtotal += row.price * row.qty\n"
     "    if subtotal > 100:\n        subtotal -= 10\n    return subtotal * (1 + tax)\n")
B = ("def cost(items, vat):\n    amount = 0\n    for item in items:\n        amount += item.price * item.qty\n    if amount > 100:\n"
     "        amount -= 10\n    return amount * (1 + vat)\n\n\nprint(cost([], 0.2))\n")


class ReviewCli(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.env.update({"CODEHUNTER_HOME": os.path.join(self.tmp, "ch"),
                         "CODEHUNTER_DATABASE_URL": "sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"),
                         "CODEHUNTER_LLM": "offline", "CODEHUNTER_EMBEDDINGS": "hash", "CODEHUNTER_REDIS_URL": "redis://127.0.0.1:9/0"})
        self.write("a.py", A)
        self.write("b.py", B)
        self.pg("add", ".")
        self.pg("commit", "-qm", "init")

    def test_scan_reports_everything_without_any_setup(self):
        out = self.pg_out("scan",)
        self.assertIn("unused-import", out)
        self.assertIn("`os` is imported but never used", out)
        self.assertIn("`unused_total` is assigned", out)
        self.assertIn("duplicate        6 lines x2: a.py:", out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "ch")))          # a scan writes nothing anywhere

    def test_scan_json_and_fail_flag_for_ci(self):
        data = json.loads(self.pg_out("scan", "--json"))
        self.assertEqual({f["kind"] for f in data["findings"]}, {"unused-import", "unused-variable", "dead-function"})
        self.assertEqual(self.pg("scan", "--fail", check=False).returncode, 1)
        self.write("a.py", "print('clean')\n")
        self.write("b.py", "print('also clean')\n")
        self.pg("add", ".")
        self.pg("commit", "-qm", "clean")
        self.assertEqual(self.pg("scan", "--fail").returncode, 0)

    def test_scan_worktree_sees_uncommitted_files(self):
        self.write("new.py", "import sys\n")
        self.assertNotIn("new.py", self.pg_out("scan",))
        self.assertIn("new.py:1", self.pg_out("scan", "--worktree"))

    def test_review_then_review_again_does_no_new_work(self):
        out = self.pg_out("review", "--code")
        self.assertIn("2 of 2 files need a review", out)
        self.assertIn("Duplicated code", out)
        self.assertIn("suggested helper: compute_result(rows, tax)", out)
        self.assertIn("return compute_result(items, vat)", out)
        self.assertIn("reviewer: offline", out)
        again = self.pg_out("review")
        self.assertIn("0 of 2 files need a review (2 reused from the last review)", again)

    def run_ids(self):
        """The runs in the review list (the database the test's `hunt` uses), oldest first."""
        from codehunter.store import Store
        store = Store("sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"))
        try:
            return [r["id"] for r in reversed(store.runs(limit=20))]
        finally:
            store.close()

    def test_reviewing_the_same_commit_again_adds_no_second_run(self):
        self.pg("review")
        (first,) = self.run_ids()
        again = self.pg_out("review")
        self.assertIn(f"run {first}: 0 of 2 files need a review", again)
        self.assertIn("no new run was added", again)
        self.assertIn("Totals:", again)                                  # the old review is shown, not nothing
        self.assertIn(f"Saved review {first}", again)                    # and it is called what it is, with no old counts
        self.assertNotIn("reviewed, 0 reused)", again)                   # that would contradict "0 of 2 files need a review"
        self.assertNotIn("reviewed 2/2", again)                          # nothing is being reviewed now
        self.assertEqual(self.run_ids(), [first])
        self.assertEqual(json.loads(self.pg_out("review", "--json"))["run"]["id"], first)
        self.assertEqual(self.run_ids(), [first])
        forced = self.pg_out("review", "--force")                        # --force really does it again
        self.assertIn("2 of 2 files need a review", forced)
        self.assertNotIn("no new run was added", forced)
        self.assertNotIn("Saved review", forced)                         # a forced review is a real new run
        self.assertIn("reviewed 2/2", forced)
        self.assertEqual(len(self.run_ids()), 2)

    def repo_names(self):
        from codehunter.store import Store
        store = Store("sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"))
        try:
            return [r["name"] for r in store.repos()]
        finally:
            store.close()

    def test_forget_takes_the_repository_out_of_the_dashboard_and_leaves_the_project_alone(self):
        self.pg("review")
        self.assertEqual(len(self.repo_names()), 1)
        before = self.pg_out("status")
        out = self.pg_out("forget")
        self.assertIn("forgot", out)
        self.assertIn("1 review run removed", out)
        self.assertEqual(self.repo_names(), [])
        self.assertEqual(self.run_ids(), [])
        self.assertEqual(self.pg_out("status"), before)                         # the project itself is untouched
        self.assertTrue(os.path.exists(os.path.join(self.work, "a.py")))
        self.assertIn("nothing to forget", self.pg_out("forget"))               # twice is harmless
        self.pg("review")                                                        # and it can be reviewed (added) again
        self.assertEqual(len(self.repo_names()), 1)

    def test_forget_all_and_forget_outside_a_repository(self):
        self.pg("review")
        self.assertIn("forgot", self.pg_out("forget", "--all"))
        self.assertEqual(self.repo_names(), [])
        self.assertIn("nothing to forget", self.pg_out("forget", "--all"))
        outside = tempfile.mkdtemp(prefix="notrepo-")
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        result = self.pg("forget", cwd=outside, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a hunt repository", result.stderr.decode())

    def test_a_new_commit_is_reviewed_even_though_an_older_one_was(self):
        self.pg("review")
        self.write("b.py", B + "\nprint('more')\n")
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-qm", "edit b")
        self.assertNotIn("no new run was added", self.pg_out("review"))
        self.assertEqual(len(self.run_ids()), 2)
        self.assertIn("no new run was added", self.pg_out("review"))
        self.assertEqual(len(self.run_ids()), 2)

    def test_a_one_file_change_reviews_one_file(self):
        self.write("c.py", "def solo():\n    return 1\n\n\nprint(solo())\n")
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-qm", "c")
        self.pg("review")
        self.write("c.py", "def solo():\n    return 2\n\n\nprint(solo())\n")
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-qm", "edit c")
        out = self.pg_out("review")
        self.assertRegex(out, r"1 of 3 files need a review \(2 reused from the last review\)")

    def test_changing_one_half_of_a_duplicate_reviews_both_halves(self):
        """The duplicate (and its suggested helper) is about both files, so both are looked at again."""
        self.pg("review")
        self.write("b.py", B + "\nprint('changed')\n")
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-qm", "edit b")
        self.assertRegex(self.pg_out("review"), r"2 of 2 files need a review")

    def test_show_status_and_json(self):
        self.pg("review")
        self.assertIn("Totals:", self.pg_out("findings"))
        data = json.loads(self.pg_out("findings", "--json"))
        self.assertEqual(data["run"]["status"], "done")
        self.assertEqual(len(data["files"]), 2)
        status = self.pg_out("reviews")
        self.assertIn("database       sqlite", status)
        self.assertIn("embeddings     hash-256", status)
        self.assertIn("offline rules", status)

    def test_show_before_any_review_explains_what_to_do(self):
        proc = self.pg("findings", check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("run `hunt review` first", proc.stderr.decode())

    def test_hook_reviews_every_commit_in_the_background(self):
        self.assertIn("automatic review is on", self.pg_out("auto", "on"))
        self.assertIn("automatic review: on", self.pg_out("auto", "status"))
        self.write("b.py", B + "\nprint('hooked')\n")
        self.pg("add", ".")
        self.tick()
        started = time.time()
        self.pg("commit", "-qm", "via hook")
        deadline = time.time() + 40
        runs = []
        while time.time() < deadline and not runs:
            time.sleep(0.3)
            if os.path.exists(os.path.join(self.tmp, "h.db")):
                sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                from codehunter.store import Store
                store = Store("sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"))
                try:
                    runs = [r for r in store.runs(limit=5) if r["status"] != "running"]
                finally:
                    store.close()
        self.assertTrue(runs, "the hook did not produce a finished review in time")
        head = self.pg_out("rev-parse", "HEAD").strip()
        self.assertEqual(runs[0]["commit_sha"], head)
        self.assertLess(started, time.time())
        self.assertIn("automatic review is off", self.pg_out("auto", "off"))
        self.assertFalse(os.path.exists(os.path.join(self.work, REPO_DIR, "hooks", "post-commit")))

    def test_hook_install_never_overwrites_someone_elses_hook(self):
        path = os.path.join(self.work, REPO_DIR, "hooks", "post-commit")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("#!/bin/sh\necho mine\n")
        proc = self.pg("auto", "on", check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("was not written by CodeHunter", proc.stderr.decode())
        self.assertIn("echo mine", self.slurp(path))

    def test_add_registers_a_repo_for_the_webhook(self):
        out = self.pg_out("watch", ".", "--remote", "Me/Project")
        self.assertIn("registered", out)
        self.assertIn("Me/Project", out)

    def test_doctor_runs_and_explains(self):
        proc = self.pg("doctor")
        text = proc.stdout.decode()
        self.assertIn("Redis", text)
        self.assertIn("fix:", text)
        self.assertIn("address is local", text)

    def test_the_review_commands_sit_in_the_one_command_table_next_to_the_git_ones(self):
        text = self.pg_out("--help")
        self.assertIn("Everyday Git", text)
        self.assertIn("Code review", text)
        for name in ("commit", "scan", "review", "findings", "reviews", "serve", "worker", "watch", "auto", "doctor", "selftest"):
            self.assertRegex(text, rf"(?m)^  {name}\s")
        self.assertNotRegex(text, r"(?i)\bpygit\b")                 # one tool with one name: no second tool inside it
        self.assertNotEqual(self.pg("hunt", "scan", check=False).returncode, 0)    # `hunt hunt scan`: there is no sub-command called hunt
        self.assertNotEqual(self.pg("nonsense", check=False).returncode, 0)

    def test_a_remote_model_address_is_refused(self):
        self.env.update({"CODEHUNTER_LLM": "ollama", "CODEHUNTER_OLLAMA_URL": "http://8.8.8.8:11434"})
        proc = self.pg("review", check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("keeps your code on your own machine", proc.stderr.decode())


if __name__ == "__main__":
    unittest.main()
