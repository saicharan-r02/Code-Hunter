"""Messages name this tool (hunt), not Git, where a person reads them."""

from __future__ import annotations

import os
import unittest

from helpers import GitTestCase


class NotARepository(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = os.path.join(self.tmp, "plain")          # an empty folder that is not a repository
        os.makedirs(self.work)

    def test_every_command_says_hunt_and_exits_128(self):
        for cmd in (["status"], ["log"], ["add", "."], ["commit", "-m", "x"], ["branch"], ["review"], ["findings"]):
            with self.subTest(cmd=cmd):
                proc = self.pg(*cmd, check=False)
                text = proc.stderr.decode()
                self.assertEqual(proc.returncode, 128, text)
                self.assertIn("fatal: not a hunt repository", text)
                self.assertIn("hunt init", text)
                self.assertNotIn("git repository", text)

    def test_init_message_stays_exactly_as_the_codecrafters_tester_expects(self):
        self.env["CODEHUNTER_REPO_DIR"] = ".git"        # the tester looks for .git; plain `hunt init` prints its own sentence (test_own_folder)
        self.assertEqual(self.pg("init").stdout, b"Initialized git directory\n")

    def test_scan_still_works_outside_a_repository(self):
        with open(os.path.join(self.work, "x.py"), "w", encoding="utf-8") as f:
            f.write("import os\n")
        proc = self.pg("scan", check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertIn("unused-import", proc.stdout.decode())


if __name__ == "__main__":
    unittest.main()
