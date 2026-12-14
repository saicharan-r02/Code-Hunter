"""Hooks need `sh`. On Windows Git's own sh.exe is often installed but not on PATH: it is found without changing PATH."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from helpers import ROOT  # noqa: F401  (puts the project on sys.path)

from codehunter import hooks
from codehunter.hooks import find_sh


def fake_system(files, on_path=None):
    """(which, is_file) for a pretend computer that has exactly the programs in ``on_path`` and the files in ``files``."""
    on_path = on_path or {}
    return (lambda name: on_path.get(name)), (lambda p: p in files)


def j(*parts):
    return os.path.join(*parts)


PF = os.path.abspath(os.sep + "pf")             # a made-up "Program Files" (with a drive letter on Windows, as find_sh sees real paths)
BASE = os.path.abspath(os.sep + "base")


class FindSh(unittest.TestCase):
    def test_sh_on_path_wins(self):
        which, is_file = fake_system(set(), {"sh": "/usr/bin/sh"})
        self.assertEqual(find_sh(which, {}, is_file), "/usr/bin/sh")

    def test_found_next_to_git_when_only_git_is_on_path(self):
        git_root = j(PF, "Git")
        sh = j(git_root, "bin", "sh.exe")
        which, is_file = fake_system({sh}, {"git": j(git_root, "cmd", "git.exe")})
        self.assertEqual(find_sh(which, {}, is_file), sh)

    def test_found_when_git_is_in_its_bin_or_mingw_folder(self):
        git_root = j(PF, "Git")
        sh = j(git_root, "bin", "sh.exe")
        for git in (j(git_root, "bin", "git.exe"), j(git_root, "mingw64", "bin", "git.exe")):
            with self.subTest(git=git):
                which, is_file = fake_system({sh}, {"git": git})
                self.assertEqual(find_sh(which, {}, is_file), sh)

    def test_found_in_the_usual_install_folders_when_nothing_is_on_path(self):
        for var, sub in (("ProgramFiles", "Git"), ("ProgramFiles(x86)", "Git"), ("LOCALAPPDATA", j("Programs", "Git"))):
            with self.subTest(var=var):
                base = BASE
                sh = j(base, sub, "bin", "sh.exe")
                which, is_file = fake_system({sh})
                self.assertEqual(find_sh(which, {var: base}, is_file), sh)

    def test_falls_back_to_usr_bin(self):
        base = PF
        sh = j(base, "Git", "usr", "bin", "sh.exe")
        which, is_file = fake_system({sh})
        self.assertEqual(find_sh(which, {"ProgramFiles": base}, is_file), sh)

    def test_none_when_there_is_no_sh_anywhere(self):
        which, is_file = fake_system(set(), {"git": j(PF, "Git", "cmd", "git.exe")})
        self.assertIsNone(find_sh(which, {"ProgramFiles": PF}, is_file))


@unittest.skipUnless(os.name == "posix" and os.path.exists("/bin/sh"), "needs a real /bin/sh to stand in for Git's sh.exe")
class RunHookLikeWindows(unittest.TestCase):
    """On Windows run_hook hands the script to the sh it finds. Pretend to be Windows (the file is not executable)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehunter-sh-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        os.makedirs(os.path.join(self.tmp, ".git", "hooks"))
        with open(os.path.join(self.tmp, ".git", "hooks", "post-commit"), "w") as f:
            f.write("#!/bin/sh\necho ran-$1 > hook-ran.txt\n")                  # no chmod: Windows has no executable bit
        self.repo = types.SimpleNamespace(git_dir=os.path.join(self.tmp, ".git"), work_tree=self.tmp)
        fake_os = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        fake_os.name = "nt"
        self.windows = mock.patch.object(hooks, "os", fake_os)

    def test_the_hook_runs_through_the_sh_that_was_found_even_when_sh_is_not_on_path(self):
        with self.windows, mock.patch.object(hooks, "find_sh", return_value="/bin/sh"):
            self.assertEqual(hooks.run_hook(self.repo, "post-commit", "x"), 0)
        with open(os.path.join(self.tmp, "hook-ran.txt")) as f:
            self.assertEqual(f.read().strip(), "ran-x")

    def test_without_any_sh_it_says_so_and_skips_the_hook(self):
        err = io.StringIO()
        with self.windows, mock.patch.object(hooks, "find_sh", return_value=None), contextlib.redirect_stderr(err):
            self.assertIsNone(hooks.run_hook(self.repo, "post-commit"))
        self.assertIn("needs 'sh'", err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "hook-ran.txt")))


if __name__ == "__main__":
    unittest.main()
