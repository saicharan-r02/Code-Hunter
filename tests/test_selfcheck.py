"""`hunt selfcheck` must pass on a healthy codehunter and fail loudly on a broken one."""

import os
import subprocess
import sys

from helpers import ROOT, GitTestCase

MAIN = os.path.join(ROOT, "codehunter", "main.py")


class SelfcheckTests(GitTestCase):
    def selfcheck(self, *flags, program=None):
        return subprocess.run([sys.executable, "-I", program or MAIN, "selfcheck", *flags], cwd=self.tmp,
                              capture_output=True, env={**os.environ, "PYTHONPATH": ""})

    def test_passes_with_real_git_as_second_opinion(self):
        proc = self.selfcheck("--offline")
        text = proc.stdout.decode()
        self.assertEqual(proc.returncode, 0, text + proc.stderr.decode())
        self.assertIn("6 of 7 stages passed (1 skipped)", text)
        self.assertNotIn("✗", text)
        self.assertIn("same ids as git", text)
        self.assertIn("own .hunt folder", text)

    def test_passes_without_real_git(self):
        proc = self.selfcheck("--offline", "--no-git")
        text = proc.stdout.decode()
        self.assertEqual(proc.returncode, 0, text + proc.stderr.decode())
        self.assertIn("real git not used", text)
        self.assertIn("skipped (real git not found", text)             # the bonus that needs git says so
        self.assertEqual(text.count("✓"), 8, text)                      # stages 1-6, the guard bonus and the own-folder bonus

    def test_leaves_nothing_behind_unless_asked(self):
        proc = self.selfcheck("--offline", "--keep")
        text = proc.stdout.decode()
        kept = text.split("temporary files kept in ")[1].split()[0]
        self.assertTrue(os.path.isdir(kept))
        import shutil
        shutil.rmtree(kept, ignore_errors=True)

    def test_a_broken_implementation_is_reported_as_failed(self):
        """Point selfcheck at a copy of codehunter whose hash-object adds a newline to the hashed data."""
        import shutil
        broken = os.path.join(self.tmp, "broken")
        shutil.copytree(os.path.join(ROOT, "codehunter"), os.path.join(broken, "codehunter"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        path = os.path.join(broken, "codehunter", "objects.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("def hash_bytes", src)
        src = src.replace("def hash_bytes(kind: str, data: bytes) -> str:",
                          "def hash_bytes(kind: str, data: bytes) -> str:\n    data = data + b'x' if kind == 'blob' and len(data) == 12 else data", 1)
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        proc = self.selfcheck("--offline", "--no-git", program=os.path.join(broken, "codehunter", "main.py"))
        text = proc.stdout.decode()
        self.assertEqual(proc.returncode, 1, text)
        self.assertIn("✗", text)
        self.assertIn("FAILED", text)
