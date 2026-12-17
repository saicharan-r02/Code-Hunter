"""``hunt selftest``: it passes on a healthy install, and it says FAIL (exit 1) when something is broken."""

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
    """Run the selftest in this process and return (exit status, everything it printed)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = selftest.main(quick=True, **kw)
    pipeline.forget_runtimes()
    return code, buf.getvalue()


def line_for(text, label):
    """The result line of one check: an icon, then the label, then the detail."""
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
    """macOS keeps its temporary folders behind a symlink (/var/folders/... is really /private/var/folders/...).

    A program started inside such a folder sees the real path, while the selftest's own process was handed the
    path with the symlink in it. Both must mean the same project, or the review one of them saves is invisible to
    the other (`hunt log --reviews` found nothing on the macOS runners of GitHub Actions)."""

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
    """The selftest is only worth running if it notices a broken program, so break things on purpose."""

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

if __name__ == "__main__":
    unittest.main()
