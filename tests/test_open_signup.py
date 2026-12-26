import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from codehunter import limits
from codehunter.settings import Settings


class OpenSignupSettings(unittest.TestCase):
    def test_open_sign_up_is_off_unless_asked_for_and_then_needs_no_code(self):
        with mock.patch.dict(os.environ, {"CODEHUNTER_SIGNUP_CODE": "abc"}, clear=False):
            os.environ.pop("CODEHUNTER_SIGNUP", None)
            closed = Settings.from_env()
            self.assertEqual((closed.open_signup, closed.signup_code), (False, "abc"))
            os.environ["CODEHUNTER_SIGNUP"] = "open"
            opened = Settings.from_env()
            self.assertEqual((opened.open_signup, opened.signup_code), (True, ""))


class Storage(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.settings = Settings(account_mb=1, account_repos=2, min_free_mb=0)

    def test_an_account_has_a_limit_on_size_and_on_repositories(self):
        os.makedirs(os.path.join(self.root, "sam", "one"))
        ask = lambda **kw: limits.storage_problem(self.settings, self.root, "sam", **kw)
        self.assertIsNone(ask(new_repo=True))
        os.makedirs(os.path.join(self.root, "sam", "two"))
        self.assertIn("2 repositories", ask(new_repo=True))
        self.assertIsNone(ask(incoming=limits.MB))
        with open(os.path.join(self.root, "sam", "one", "big"), "wb") as f:
            f.write(b"x" * limits.MB)
        self.assertIn("1 MB", ask(incoming=1))

    def test_a_nearly_full_disk_takes_no_new_data(self):
        self.settings.min_free_mb = 10 ** 9
        self.assertIn("disk space", limits.storage_problem(self.settings, os.path.join(self.root, "not-there-yet"), "sam"))

    def test_five_new_accounts_an_hour_for_one_address(self):
        rate = limits.SignupRate()
        stamps = [rate.take("1.2.3.4") for _ in range(limits.SIGNUPS_PER_HOUR)]
        self.assertNotIn(None, stamps)
        self.assertIsNone(rate.take("1.2.3.4"))
        self.assertIsNotNone(rate.take("5.6.7.8"))
        rate.give_back("1.2.3.4", stamps[0])
        self.assertIsNotNone(rate.take("1.2.3.4"))


if __name__ == "__main__":
    unittest.main()
