"""The launcher scripts must carry the run permission in Git.

CodeCrafters starts `your_program.sh` directly, and `bin/hunt` is meant to be started the same way. Git remembers that
permission per file. A file added from Windows (or unpacked from a zip there) is stored without it, and then every
checkout on Linux or macOS - including GitHub Actions - cannot run the script.
"""

import os
import unittest

from helpers import ROOT

SCRIPTS = ("your_program.sh", "bin/hunt")


class LauncherPermissions(unittest.TestCase):
    def test_the_scripts_can_be_run_directly(self):
        missing = [rel for rel in SCRIPTS if not os.access(os.path.join(ROOT, *rel.split("/")), os.X_OK)]
        self.assertEqual(missing, [],
                         "these files cannot be run directly: " + ", ".join(missing) + "\n"
                         "Fix it once, in the project folder:\n"
                         "    git update-index --chmod=+x " + " ".join(SCRIPTS) + "\n"
                         "    git commit -m \"Make the launcher scripts executable\"\n"
                         "    git push origin main")


if __name__ == "__main__":
    unittest.main()
