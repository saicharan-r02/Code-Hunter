"""health (the checkup) and undo (take back the last operation); undo results are verified with real git."""

import json
import os

import test_toolkit
from test_toolkit import DAY0

AWS = "AKIAZ7XQ4NM2LPR5TVWB"


class HealthTests(test_toolkit.ToolkitCase):
    def good_repo(self):
        self.commit_at(DAY0, "chore: initial", {"README.md": "# project\n", "LICENSE": "MIT\n", ".gitignore": "*.pyc\n",
                                                 "src/app.py": "print(1)\n"})
        self.commit_at(DAY0 + 3600, "feat: more", {"src/more.py": "x = 1\n"})

    def checks(self, *args, check=True):
        proc = self.pg("health", "--json", *args, check=check)
        return json.loads(proc.stdout), proc.returncode

    def status_of(self, data, name):
        return next(c for c in data["checks"] if c["name"] == name)

    def test_a_tidy_repository_scores_full_marks(self):
        self.good_repo()
        proc = self.pg("health")
        text = proc.stdout.decode()
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Score: 100/100 (excellent)", text)
        self.assertIn("✓ Integrity", text)
        self.assertRegex(text, r"✓ Integrity\s+\d+ objects verified")
        data, rc = self.checks()
        self.assertEqual((data["score"], rc), (100, 0))
        self.assertEqual(self.status_of(data, "Work tree")["summary"], "clean")
        self.assertIn("100% of the last 2 commits", self.status_of(data, "Commit messages")["summary"])

    def test_missing_project_files_cost_points_but_do_not_fail(self):
        self.commit_at(DAY0, "feat: bare", {"a.py": "x = 1\n"})
        data, rc = self.checks()
        self.assertEqual(rc, 0)
        self.assertEqual(self.status_of(data, "Project files")["summary"], "missing: README, LICENSE, .gitignore")
        self.assertEqual(data["score"], 89)
        self.assertEqual(data["rating"], "good")

    def test_secrets_and_conflict_markers_fail_the_run(self):
        self.good_repo()
        self.write("cfg.py", f'KEY = "{AWS}"\n')
        self.write("merged.txt", "a\n<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> topic\n")
        self.pg("add", ".")
        self.pg("commit", "-qm", "wip", "--no-guard")
        data, rc = self.checks(check=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.status_of(data, "Secrets")["status"], "fail")
        self.assertIn("cfg.py:1", self.status_of(data, "Secrets")["details"][0])
        self.assertNotIn(AWS, json.dumps(data))
        self.assertEqual(self.status_of(data, "Conflict markers")["details"], ["merged.txt"])
        self.assertEqual(data["score"], 100 - 15 - 15)

    def test_large_files_in_the_tree_and_in_history(self):
        self.good_repo()
        self.commit_at(DAY0 + 7200, "feat: asset", {"big.bin": os.urandom(1_200_000)})
        self.commit_at(DAY0 + 8000, "feat: huge", {"huge.bin": os.urandom(5_300_000)})
        self.pg("rm", "huge.bin")
        self.pg("commit", "-qm", "chore: drop huge")
        quick, _ = self.checks("--quick")
        full, _ = self.checks()
        self.assertEqual(self.status_of(quick, "Large files")["summary"], "1 file over 1.0 MB in the tree")
        self.assertIn("big.bin", self.status_of(quick, "Large files")["details"][0])
        self.assertIn("1 more in history", self.status_of(full, "Large files")["summary"])
        self.assertEqual(full["score"], quick["score"] - 5)

    def test_tracked_clutter_but_not_env_examples(self):
        self.good_repo()
        self.write("__pycache__/x.cpython-313.pyc", "bytes")
        self.write(".env", "TOKEN=x\n")
        self.write(".env.example", "TOKEN=\n")
        self.write("debug.log", "log\n")
        self.write(".gitignore", "")                                    # nothing ignored, so everything adds
        self.pg("add", ".")
        self.pg("commit", "-qm", "chore: oops")
        data, _ = self.checks()
        clutter = self.status_of(data, "Tracked clutter")
        self.assertEqual(clutter["status"], "warn")
        listed = " ".join(clutter["details"])
        self.assertIn("__pycache__/x.cpython-313.pyc", listed)
        self.assertIn(".env", listed)
        self.assertIn("debug.log", listed)
        self.assertNotIn(".env.example", listed)

    def test_merged_and_stale_branches(self):
        self.good_repo()
        self.pg("branch", "done")                                        # at HEAD: merged
        self.pg("switch", "-c", "old-idea")
        self.commit_at(DAY0 - 200 * 86400, "feat: abandoned", {"idea.txt": "i\n"})
        self.pg("switch", "main")
        self.env["CODEHUNTER_NOW"] = str(DAY0 + 86400)
        data, _ = self.checks()
        details = " ".join(self.status_of(data, "Branches")["details"])
        self.assertIn("already merged into main: done", details)
        self.assertIn("untouched for 90+ days: old-idea", details)
        self.assertEqual(self.status_of(data, "Branches")["penalty"], 2)

    def test_a_corrupt_object_is_reported(self):
        self.good_repo()
        sha = self.pg_out("rev-parse", "HEAD:src/app.py").strip()
        path = os.path.join(self.work, ".git", "objects", sha[:2], sha[2:])
        os.chmod(path, 0o644)
        with open(path, "wb") as f:
            f.write(b"garbage")
        data, rc = self.checks(check=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.status_of(data, "Integrity")["status"], "fail")
        self.assertLessEqual(data["score"], 60)
        self.assertEqual(len(data["checks"]), 10)                       # the other checks still ran

    def test_work_tree_counts_and_empty_repository(self):
        self.good_repo()
        self.write("src/app.py", "print(2)\n")
        self.write("new.txt", "n\n")
        self.write("staged.txt", "s\n")
        self.pg("add", "staged.txt")
        data, _ = self.checks()
        self.assertEqual(self.status_of(data, "Work tree")["summary"], "1 staged, 1 modified, 1 untracked")
        empty = self.pg_repo("empty")
        self.assertIn("no commits", self.pg_out("health", cwd=empty))

    def test_todo_marker_count_is_reported(self):
        self.good_repo()
        self.commit_at(DAY0 + 9000, "docs: notes", {"n.py": "# TODO: a\n# FIXME: b\n"})
        data, _ = self.checks()
        self.assertEqual(self.status_of(data, "Notes to self")["summary"], "2 TODO/FIXME markers (see `hunt todo`)")


class UndoTests(test_toolkit.ToolkitCase):
    def setUp(self):
        super().setUp()
        self.base = self.commit_at(DAY0, "chore: base", {"a.txt": "a\n"})

    def porcelain(self):
        return self.git_out("status", "--porcelain").strip()

    def assertHealthyForRealGit(self):
        self.assertFsckClean()
        self.assertIn("undo", self.git_out("reflog", "-n", "3"))

    def test_undo_a_commit_keeps_the_work_staged(self):
        tip = self.commit_at(DAY0 + 3600, "feat: forgot a file", {"b.txt": "b\n"})
        proc = self.pg("undo")
        self.assertIn("your changes are staged", proc.stdout.decode())
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), self.base)
        self.assertEqual(self.porcelain(), "A  b.txt")
        self.assertEqual(self.slurp(os.path.join(self.work, "b.txt")), "b\n")
        self.assertHealthyForRealGit()
        self.write("c.txt", "c\n")                                       # add the forgotten file and commit again
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-qm", "feat: with both files")
        self.assertEqual(self.git_out("show", "--stat", "--format=", "HEAD").count("txt"), 2)
        self.assertNotEqual(self.git_out("rev-parse", "HEAD").strip(), tip)

    def test_undo_an_amend_returns_to_the_unamended_commit(self):
        first = self.commit_at(DAY0 + 3600, "feat: typo in mesage", {"b.txt": "b\n"})
        self.tick()
        self.pg("commit", "--amend", "-qm", "feat: typo in message")
        self.assertNotEqual(self.git_out("rev-parse", "HEAD").strip(), first)
        self.pg("undo")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), first)
        self.assertEqual(self.porcelain(), "")                           # amend changed only the message

    def test_undo_twice_is_redo(self):
        tip = self.commit_at(DAY0 + 3600, "feat: b", {"b.txt": "b\n"})
        self.pg("undo")
        self.pg("undo")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), tip)
        self.assertEqual(self.porcelain(), "")
        self.assertHealthyForRealGit()

    def test_undo_a_merge_restores_files_and_a_second_undo_redoes_it(self):
        self.pg("switch", "-c", "topic")
        self.commit_at(DAY0 + 3600, "feat: topic", {"t.txt": "t\n"})
        self.pg("switch", "main")
        main_tip = self.commit_at(DAY0 + 7200, "feat: main", {"m.txt": "m\n"})
        self.tick()
        self.pg("merge", "-m", "Merge topic", "topic")
        merged = self.git_out("rev-parse", "HEAD").strip()
        self.assertTrue(os.path.exists(os.path.join(self.work, "t.txt")))
        self.pg("undo")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), main_tip)
        self.assertFalse(os.path.exists(os.path.join(self.work, "t.txt")))
        self.assertEqual(self.porcelain(), "")
        self.pg("undo")                                                  # undo the undo
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), merged)
        self.assertTrue(os.path.exists(os.path.join(self.work, "t.txt")))
        self.assertEqual(self.porcelain(), "")
        self.assertHealthyForRealGit()

    def test_undo_a_fast_forward_merge(self):
        self.pg("switch", "-c", "topic")
        tip = self.commit_at(DAY0 + 3600, "feat: topic", {"t.txt": "t\n"})
        self.pg("switch", "main")
        self.pg("merge", "topic")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), tip)
        self.pg("undo")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), self.base)
        self.assertFalse(os.path.exists(os.path.join(self.work, "t.txt")))

    def test_undo_reset_hard_brings_the_commit_and_files_back(self):
        tip = self.commit_at(DAY0 + 3600, "feat: b", {"b.txt": "b\n"})
        self.pg("reset", "--hard", "HEAD~1")
        self.assertFalse(os.path.exists(os.path.join(self.work, "b.txt")))
        self.pg("undo")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), tip)
        self.assertEqual(self.slurp(os.path.join(self.work, "b.txt")), "b\n")
        self.assertEqual(self.porcelain(), "")

    def test_undo_a_rebase(self):
        self.pg("switch", "-c", "topic")
        topic = self.commit_at(DAY0 + 3600, "feat: topic", {"t.txt": "t\n"})
        self.pg("switch", "main")
        self.commit_at(DAY0 + 7200, "feat: main", {"m.txt": "m\n"})
        self.pg("switch", "topic")
        self.tick()
        self.pg("rebase", "main")
        self.assertNotEqual(self.git_out("rev-parse", "HEAD").strip(), topic)
        self.pg("undo")
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), topic)
        self.assertFalse(os.path.exists(os.path.join(self.work, "m.txt")))
        self.assertEqual(self.porcelain(), "")

    def test_undo_a_checkout_goes_back_where_you_were(self):
        self.pg("branch", "other")
        self.pg("switch", "other")
        self.pg("undo")
        self.assertEqual(self.git_out("symbolic-ref", "HEAD").strip(), "refs/heads/main")
        self.pg("checkout", "-q", self.base)                             # detach, then undo
        self.assertEqual(self.git("symbolic-ref", "-q", "HEAD", check=False).returncode, 1)
        self.pg("undo")
        self.assertEqual(self.git_out("symbolic-ref", "HEAD").strip(), "refs/heads/main")

    def test_undo_refuses_to_overwrite_uncommitted_work_and_changes_nothing(self):
        self.pg("switch", "-c", "topic")
        self.commit_at(DAY0 + 3600, "feat: topic edits a", {"a.txt": "from topic\n"})
        self.pg("switch", "main")
        self.pg("merge", "topic")
        merged = self.git_out("rev-parse", "HEAD").strip()
        self.write("a.txt", "my unsaved edit\n")
        proc = self.pg("undo", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("would be overwritten", proc.stderr.decode())
        self.assertEqual(self.git_out("rev-parse", "HEAD").strip(), merged)
        self.assertEqual(self.slurp(os.path.join(self.work, "a.txt")), "my unsaved edit\n")
        self.write("a.txt", "from topic\n")                               # back to the merged content...
        self.write("scratch.txt", "unrelated untracked file\n")           # ...plus an unrelated file: fine
        self.pg("undo")
        self.assertEqual(self.slurp(os.path.join(self.work, "scratch.txt")), "unrelated untracked file\n")
        self.assertEqual(self.slurp(os.path.join(self.work, "a.txt")), "a\n")

    def test_refusals_nothing_recorded_first_commit_and_unfinished_merge(self):
        empty = self.pg_repo("empty")
        self.assertNotEqual(self.pg("undo", cwd=empty, check=False).returncode, 0)
        fresh = self.pg_repo("fresh")
        self.write("x.txt", "x\n", cwd=fresh)
        self.pg("add", ".", cwd=fresh)
        self.pg("commit", "-qm", "only commit", cwd=fresh)
        proc = self.pg("undo", cwd=fresh, check=False)
        self.assertIn("very first commit", proc.stderr.decode())
        self.pg("switch", "-c", "x1")
        self.commit_at(DAY0 + 3600, "x1", {"a.txt": "x1\n"})
        self.pg("switch", "main")
        self.commit_at(DAY0 + 7200, "main", {"a.txt": "main\n"})
        self.pg("merge", "x1", check=False)                              # conflicts: merge in progress
        busy = self.pg("undo", check=False)
        self.assertNotEqual(busy.returncode, 0)
        self.assertIn("merge is in progress", busy.stderr.decode())

    def test_list_and_dry_run(self):
        self.commit_at(DAY0 + 3600, "feat: one", {"b.txt": "b\n"})
        self.commit_at(DAY0 + 7200, "feat: two", {"c.txt": "c\n"})
        listing = self.pg_out("undo", "--list").splitlines()
        self.assertRegex(listing[0], r"^  1  commit: feat: two   \[[0-9a-f]{7} → [0-9a-f]{7}\]$")
        self.assertRegex(listing[1], r"^  2  commit: feat: one")
        self.assertEqual(len(self.pg_out("undo", "--list", "-n", "2").splitlines()), 2)
        before = self.git_out("rev-parse", "HEAD")
        dry = self.pg_out("undo", "--dry-run")
        self.assertIn("Would move main back to", dry)
        self.assertEqual(self.git_out("rev-parse", "HEAD"), before)
