"""Words and flags may come in any order, whichever Python runs hunt.

Plain argparse before Python 3.12.7 refuses `hunt push origin --delete feature` ("unrecognized arguments: feature"),
because the optional word `remote` closes the list of refspecs before the flag.
"""

import sys
import unittest

from helpers import ROOT

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter.main import build_parser                                  # noqa: E402


class FlagsAmongWords(unittest.TestCase):
    def parse(self, *argv):
        return build_parser().parse_args(list(argv))

    def test_push_delete_in_every_order_git_accepts(self):
        for argv in (("push", "origin", "--delete", "feature"), ("push", "--delete", "origin", "feature"),
                     ("push", "origin", "feature", "--delete"), ("push", "-d", "origin", "feature")):
            args = self.parse(*argv)
            self.assertTrue(args.delete, argv)
            self.assertEqual((args.remote, args.refspecs), ("origin", ["feature"]), argv)

    def test_the_ordinary_push_forms_still_read_the_same(self):
        args = self.parse("push", "-u", "origin", "main")
        self.assertEqual((args.remote, args.refspecs, args.set_upstream), ("origin", ["main"], True))
        args = self.parse("push", "origin", "main", "-u")
        self.assertEqual((args.remote, args.refspecs, args.set_upstream), ("origin", ["main"], True))
        args = self.parse("push")
        self.assertEqual((args.remote, args.refspecs), (None, []))

    def test_a_command_that_takes_the_rest_keeps_every_word(self):
        args = self.parse("bisect", "run", "sh", "-c", "exit 0")
        self.assertEqual((args.action, args.rest), ("run", ["sh", "-c", "exit 0"]))

    def test_words_after_a_double_dash_are_paths(self):
        args = self.parse("restore", "--", "a.txt", "b.txt")
        self.assertEqual(args.paths, ["a.txt", "b.txt"])


if __name__ == "__main__":
    unittest.main()
