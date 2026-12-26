import contextlib
import importlib
import io
import os
import re
import sys
import unittest
from unittest import mock

from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter import pipeline, selftest                                    # noqa: E402


def run_selftest(**kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = selftest.main(quick=True, **kw)
    pipeline.forget_runtimes()
    return code, buf.getvalue()


def line_for(text, label):
    return next(line for line in text.splitlines() if re.match(rf"\s+\S+\s+{re.escape(label)}\s", line))


class Healthy(GitTestCase):
    def test_the_command_passes_end_to_end(self):
        proc = self.pg("selftest", "--quick", cwd=self.tmp, check=False)
        out = proc.stdout.decode(errors="replace") if isinstance(proc.stdout, bytes) else proc.stdout
        self.assertEqual(proc.returncode, 0, out + proc.stderr.decode(errors="replace"))      # the failing line is in `out`
        self.assertIn("0 failed", out)
        for label in ("the 7 stages", "init, add, commit, log", "commit and status", "scan", "review + helper function", "log and show",
                      "nothing changed", "one file changed", "fixing a finding", "auto on / off", "dashboard + webhook", "your own server"):
            self.assertRegex(line_for(out, label), r"^\s+(✓|ok)\s", label)
        self.assertIn("skipped by --quick", out)

    def test_it_leaves_nothing_behind(self):
        import tempfile
        before = {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("codehunter-selftest-")}
        code, out = run_selftest()
        self.assertEqual(code, 0, out)
        self.assertEqual({n for n in os.listdir(tempfile.gettempdir()) if n.startswith("codehunter-selftest-")}, before)

    def test_keep_leaves_the_project_for_you_to_look_at(self):
        import shutil
        code, out = run_selftest(keep=True)
        self.assertEqual(code, 0, out)
        folder = next(l for l in out.splitlines() if "were kept in" in l).split("kept in ")[1].strip()
        project = os.path.join(folder, "project")
        self.assertTrue(os.path.isdir(os.path.join(project, ".git")) or os.path.isdir(os.path.join(project, ".hunt")))
        shutil.rmtree(folder, ignore_errors=True)


@unittest.skipIf(os.name == "nt", "needs symbolic links")
class BehindASymlink(GitTestCase):
    """macOS temporary paths may resolve through symlinks, so both processes must normalize them."""

    def make_link(self):
        real = os.path.join(self.tmp, "real-tmp")
        link = os.path.join(self.tmp, "link-tmp")
        os.makedirs(real)
        os.symlink(real, link)
        return real, link

    def test_one_folder_has_one_id_however_it_is_reached(self):
        from codehunter import indexer
        from codehunter.repo import Repository
        real, link = self.make_link()
        os.makedirs(os.path.join(real, "proj"))
        ids = {indexer.repo_id_for(Repository(os.path.join(base, "proj"))) for base in (real, link)}
        self.assertEqual(len(ids), 1, ids)

    def test_the_selftest_passes_in_a_temporary_folder_behind_a_symlink(self):
        import tempfile
        _, link = self.make_link()
        with mock.patch.object(tempfile, "tempdir", link):
            code, out = run_selftest()
        self.assertEqual(code, 0, out)
        self.assertRegex(line_for(out, "log and show"), r"^\s+(✓|ok)\s")


class Broken(GitTestCase):

    def test_a_reviewer_that_reviews_everything_every_time_is_caught(self):
        real = pipeline.start_review
        with mock.patch.object(pipeline, "start_review", lambda *a, **k: real(*a, **{**k, "force": True})):
            code, out = run_selftest()
        self.assertEqual(code, 1)
        self.assertRegex(line_for(out, "nothing changed"), r"✗|FAIL")
        self.assertRegex(line_for(out, "one file changed"), r"✗|FAIL")
        self.assertRegex(line_for(out, "scan"), r"^\s+(✓|ok)\s")                 # the checks that were fine still pass
        self.assertIn("Copy everything above", out)

    def test_missing_ai_packages_are_named_with_the_fix_and_dependent_steps_skip(self):
        real = importlib.import_module

        def fake(name, *a, **k):
            if name.startswith(("langgraph", "langchain_core")):
                raise ImportError(name)
            return real(name, *a, **k)
        with mock.patch("importlib.import_module", fake):
            code, out = run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("missing: langgraph, langchain-core", out)
        self.assertIn("python -m pip install", out)
        self.assertRegex(line_for(out, "review + helper function"), r"^\s+-\s")      # skipped, not a second confusing failure
        self.assertRegex(line_for(out, "scan"), r"^\s+(✓|ok)\s")                      # scan needs no packages

    def test_a_broken_analyser_is_caught_by_the_scan_check(self):
        with mock.patch.object(selftest.Lab, "codehunter", autospec=True, side_effect=lambda lab, *a, **k: (
                mock.Mock(stdout='{"findings": [], "clones": []}', returncode=0) if a[:1] == ("scan",) else real_codehunter(lab, *a, **k))):
            code, out = run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("did not find", line_for(out, "scan"))

    def test_missing_dashboard_files_are_caught(self):
        from codehunter import server
        with mock.patch.object(server, "WEB_DIST", os.path.join(self.tmp, "nowhere")):
            code, out = run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("dashboard files are missing", line_for(out, "dashboard + webhook"))

    def test_a_server_that_accepts_unsigned_webhooks_is_caught(self):
        from codehunter import triggers
        with mock.patch.object(triggers, "verify_signature", lambda *a, **k: True):
            code, out = run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("unsigned webhook", line_for(out, "dashboard + webhook"))

    def test_a_crash_inside_a_check_is_a_failed_line_not_a_traceback(self):
        with mock.patch.object(selftest.Lab, "scan", side_effect=RuntimeError("boom")):
            code, out = run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError: boom", line_for(out, "scan"))
        self.assertNotIn("Traceback", out)


real_codehunter = selftest.Lab.codehunter


class SharedWithWorkers(GitTestCase):
    """Check that worker containers can access the shared project directory."""

    def lab(self):
        lab = selftest.Lab()
        self.addCleanup(lab.cleanup)
        with open(os.path.join(lab.repo, "a.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        return lab

    def test_the_sample_project_is_copied_into_the_shared_folder(self):
        lab = self.lab()
        with mock.patch.dict(os.environ, {"CODEHUNTER_SHARED_DIR": self.tmp}):
            folder = lab.copy_for_workers()
        self.assertEqual(os.path.dirname(folder), self.tmp)
        self.assertEqual(lab.repo, os.path.join(folder, "project"))
        self.assertTrue(os.path.isfile(os.path.join(lab.repo, "a.py")))

    def test_without_a_shared_folder_nothing_is_copied(self):
        lab = self.lab()
        before = lab.repo
        with mock.patch.dict(os.environ, {"CODEHUNTER_SHARED_DIR": ""}):
            self.assertEqual(lab.copy_for_workers(), "")
        self.assertEqual(lab.repo, before)

    def test_a_shared_folder_that_cannot_be_used_says_what_to_do(self):
        lab = self.lab()
        with mock.patch.dict(os.environ, {"CODEHUNTER_SHARED_DIR": os.path.join(self.tmp, "not-there")}):
            with self.assertRaises(selftest.Failure) as caught:
                lab.copy_for_workers()
        self.assertIn("chown 1000 repos", str(caught.exception))

    def check_queue(self, redis_url, up, workers):
        lab = self.lab()
        with mock.patch.dict(os.environ, {"CODEHUNTER_REDIS_URL": redis_url}), \
                mock.patch.object(pipeline, "broker_up", return_value=up), \
                mock.patch.object(pipeline, "workers_online", return_value=workers):
            lab.redis_and_workers(selftest.Settings(redis_url=redis_url or "redis://127.0.0.1:9/0"))

    def test_a_redis_that_was_set_up_but_is_missing_is_a_failure(self):
        for up, expected in ((False, "docker compose up -d redis"), (True, "docker compose up -d worker")):
            with self.assertRaises(selftest.Failure) as caught:
                self.check_queue("redis://redis:6379/0", up, [])
            self.assertIn(expected, str(caught.exception))

    def test_without_redis_set_up_the_queue_check_is_only_skipped(self):
        for up in (False, True):
            with self.assertRaises(selftest.Skip):
                self.check_queue("", up, [])

if __name__ == "__main__":
    unittest.main()
