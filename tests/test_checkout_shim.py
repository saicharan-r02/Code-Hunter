"""The CodeCrafters tester starts app/main.py. stages/codecrafters_main.py must make that start the one real program."""

import os
import shutil
import subprocess
import sys
import unittest

from helpers import ROOT, GitTestCase


class CodeCraftersCheckout(GitTestCase):
    def setUp(self):
        super().setUp()
        self.checkout = os.path.join(self.tmp, "codecrafters-git-python")
        shutil.copytree(os.path.join(ROOT, "codehunter"), os.path.join(self.checkout, "codehunter"),
                        ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
        os.makedirs(os.path.join(self.checkout, "app"))
        shutil.copy(os.path.join(ROOT, "stages", "codecrafters_main.py"), os.path.join(self.checkout, "app", "main.py"))
        open(os.path.join(self.checkout, "app", "__init__.py"), "w").close()

    def run_it(self, *args, module=True, cwd=None):
        cmd = [sys.executable, "-m", "app.main", *args] if module else [sys.executable, os.path.join(self.checkout, "app", "main.py"), *args]
        return subprocess.run(cmd, cwd=cwd or self.checkout, capture_output=True, text=True, env=self.env, timeout=120)

    def test_the_command_the_tester_uses_starts_the_real_program(self):
        proc = self.run_it("--version")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hunt version", proc.stdout)

    def test_it_also_works_when_started_by_path_from_another_folder(self):
        proc = self.run_it("--version", module=False, cwd=self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hunt version", proc.stdout)

    def test_the_stage_commands_run_through_it(self):
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        self.assertEqual(self.run_it("init", cwd=work, module=False).returncode, 0)
        self.assertTrue(os.path.isfile(os.path.join(work, ".git", "HEAD")))


if __name__ == "__main__":
    unittest.main()
