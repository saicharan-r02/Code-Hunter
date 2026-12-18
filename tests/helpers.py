"""Shared test scaffolding: run codehunter and real git side by side in temp dirs."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from gitserver import NO_BACKGROUND_WORK

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Most tests put hunt and real git side by side in one folder, so they run in the compat mode that keeps the
# repository in .git. tests/test_own_folder.py (and a few more) run hunt as the user runs it: with .hunt.
# Set CODEHUNTER_REPO_DIR=.hunt to run the whole suite that way.
os.environ.setdefault("CODEHUNTER_REPO_DIR", ".git")
if ROOT not in sys.path:          # let tests import `app` however they are launched
    sys.path.insert(0, ROOT)


# How codehunter is started: like your_program.sh, never with the current directory on the import path,
# so a project that contains codehunter.py or codehunter/ cannot shadow codehunter's own package.
LAUNCH = ("import sys\nroot = sys.argv.pop(1)\n"
          "sys.path[:] = [root] + [p for p in sys.path if p not in ('', '.')]\n"
          "from codehunter.main import main\nsys.exit(main())")


def pgvector_problem(uri: str) -> str:
    """"" when the test PostgreSQL server can load the pgvector extension, else a sentence saying why it cannot.

    The Postgres tests are about codehunter, not about the server binary that pixeltable-pgserver brings along. On one
    GitHub runner that binary crashed while loading pgvector ("server closed the connection unexpectedly") although the
    very same test passed on the next job: such a machine skips these tests, with the reason, instead of failing them."""
    import time
    import psycopg
    last = ""
    for attempt in range(2):                                      # a crash makes the server restart itself: one more try
        try:
            with psycopg.connect(uri, autocommit=True, connect_timeout=30) as c:
                c.execute("CREATE EXTENSION IF NOT EXISTS vector")
            return ""
        except psycopg.Error as exc:
            last = f"{type(exc).__name__}: {str(exc).strip().splitlines()[0] if str(exc).strip() else ''}"
            time.sleep(3)
    return f"the test PostgreSQL server of this computer cannot load pgvector ({last})"


def launcher(path: str) -> list[str]:
    """How to start one of the launcher scripts (your_program.sh, bin/hunt).

    The scripts must carry the run permission in Git, because that is how CodeCrafters starts them
    (tests/test_launchers.py checks it and says how to fix it). When they do not, the other tests still run
    them through `sh`, so one missing permission shows up as one clear failure, not as dozens of confusing ones."""
    return [path] if os.access(path, os.X_OK) else ["sh", path]


class GitTestCase(unittest.TestCase):
    """Each test gets an empty sandbox and helpers to drive both implementations."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehunter-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.env = {
            **os.environ,
            "HOME": home,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test Author",
            "GIT_AUTHOR_EMAIL": "author@example.com",
            "GIT_COMMITTER_NAME": "Test Committer",
            "GIT_COMMITTER_EMAIL": "committer@example.com",
            "PYTHONPATH": ROOT,
            "LC_ALL": "C",
            **NO_BACKGROUND_WORK,
        }
        self.clock = 0
        self.tick()

    # ---------------------------------------------------------- running things
    def tick(self):
        """Advance the fake clock so commits get distinct, reproducible dates."""
        self.clock += 1
        stamp = f"{1_700_000_000 + self.clock * 3600} +0000"
        self.env["GIT_AUTHOR_DATE"] = stamp
        self.env["GIT_COMMITTER_DATE"] = stamp

    def _run(self, cmd, cwd, check, input_):
        proc = subprocess.run(cmd, cwd=cwd, env=self.env, input=input_,
                              capture_output=True)
        if check and proc.returncode != 0:
            self.fail(f"{' '.join(map(str, cmd))} failed ({proc.returncode}):\n"
                      f"{proc.stderr.decode(errors='replace')}")
        return proc

    def pg(self, *args, cwd=None, check=True, input=None):
        return self._run([sys.executable, "-c", LAUNCH, ROOT, *args], cwd or self.work, check, input)

    def git(self, *args, cwd=None, check=True, input=None):
        return self._run(["git", *args], cwd or self.work, check, input)

    def pg_out(self, *args, **kw) -> str:
        return self.pg(*args, **kw).stdout.decode()

    def git_out(self, *args, **kw) -> str:
        return self.git(*args, **kw).stdout.decode()

    # ------------------------------------------------------------- fixtures
    def slurp(self, path, mode="r"):
        with open(path, mode) as f:
            return f.read()

    def new_dir(self, name="work") -> str:
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        return path

    def real_repo(self, name="work") -> str:
        path = self.new_dir(name)
        self.git("init", "-q", "-b", "main", cwd=path)
        return path

    def pg_repo(self, name="work") -> str:
        path = self.new_dir(name)
        self.pg("init", cwd=path)
        return path

    def write(self, rel, content="", cwd=None, mode=None):
        path = os.path.join(cwd or self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content.encode() if isinstance(content, str) else content)
        if mode is not None:
            os.chmod(path, mode)
        return path

    def assertSameOutput(self, pg_args, git_args=None, cwd=None):
        mine = self.pg(*pg_args, cwd=cwd).stdout.decode()
        theirs = self.git(*(git_args or pg_args), cwd=cwd).stdout.decode()
        self.assertEqual(mine, theirs, f"output of `{' '.join(pg_args)}` differs from git")
        return mine

    def assertFsckClean(self, cwd=None):
        proc = self.git("fsck", "--strict", cwd=cwd, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())


class Twin(GitTestCase):
    """A codehunter repo (self.a) and a real-git repo (self.b) that receive the same commands."""

    def setUp(self):
        super().setUp()
        self.env["GIT_EDITOR"] = "true"                 # `--continue` must not open an editor
        self.a = self.pg_repo("pg")
        self.b = self.real_repo("git")

    def both(self, *args, check=True):
        return self.pg(*args, cwd=self.a, check=check), self.git(*args, cwd=self.b, check=check)

    def put(self, rel, content):
        self.write(rel, content, cwd=self.a)
        self.write(rel, content, cwd=self.b)

    def commit(self, rel, content, msg, author=None):
        self.put(rel, content)
        self.both("add", ".")
        self.tick()
        saved = {k: self.env[k] for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL")}
        if author:
            self.env["GIT_AUTHOR_NAME"], self.env["GIT_AUTHOR_EMAIL"] = author, f"{author.lower().replace(' ', '.')}@example.com"
        try:
            self.both("commit", "-qm", msg)
        finally:
            self.env.update(saved)

    def seen(self, cwd, *args):
        runner = self.pg_out if cwd == self.a else self.git_out
        return runner(*args, cwd=cwd)

    def assertSameState(self, log_args=("--format=%H %s",)):
        for args in (("rev-parse", "HEAD"), ("log", *log_args), ("status", "--porcelain"),
                     ("rev-parse", "--abbrev-ref", "HEAD")):
            self.assertEqual(self.seen(self.a, *args), self.seen(self.b, *args), " ".join(args))
        self.assertFsckClean(cwd=self.a)

    def build_fork(self):
        """main: base -> m1 ; feature: base -> f1 -> f2 (f1/f2 touch different files)."""
        self.commit("base.txt", "one\ntwo\nthree\nfour\nfive\n", "base")
        self.both("switch", "-c", "feature")
        self.commit("f1.txt", "feature one\n", "feature: add f1")
        self.commit("f2.txt", "feature two\n", "feature: add f2")
        self.both("switch", "main")
        self.commit("m1.txt", "main one\n", "main: add m1")
