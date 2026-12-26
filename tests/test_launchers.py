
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
