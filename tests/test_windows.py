"""Things that only go wrong on Windows, checked here by static scans and by simulating its settings.

Windows turns "\\n" into "\\r\\n" in text files, has no executable bit and (usually) no symlinks.
Real git copes by writing LF itself and by setting core.filemode=false / core.symlinks=false; so do we.
"""

import ast
import glob
import os
import sys

from helpers import ROOT, GitTestCase, Twin


def _calls(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node


class StaticScans(GitTestCase):
    def sources(self):
        for path in sorted(glob.glob(os.path.join(ROOT, "codehunter", "*.py"))):
            with open(path, encoding="utf-8") as f:
                yield path, ast.parse(f.read())

    def test_every_text_mode_write_pins_the_newline(self):
        """open(..., "w") without newline="\\n" would write CRLF into HEAD, refs and config on Windows."""
        bad = []
        for path, tree in self.sources():
            for call in _calls(tree):
                name = ast.unparse(call.func)
                if name not in ("open", "os.fdopen", "io.open"):
                    continue
                mode = None
                if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
                    mode = call.args[1].value
                for kw in call.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                        mode = kw.value.value
                if isinstance(mode, str) and ("w" in mode or "a" in mode or "x" in mode) and "b" not in mode:
                    if not any(kw.arg == "newline" for kw in call.keywords):
                        bad.append(f"{os.path.basename(path)}:{call.lineno}")
        self.assertEqual(bad, [], "text-mode writes that would use CRLF on Windows")

    def test_no_posix_only_modules(self):
        banned = {"fcntl", "termios", "pwd", "grp", "resource", "readline"}
        found = []
        for path, tree in self.sources():
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    names = [node.module.split(".")[0]]
                found += [f"{os.path.basename(path)}: {n}" for n in names if n in banned]
        self.assertEqual(found, [])

    def test_codehunter_text_files_come_out_with_lf_only(self):
        repo = self.pg_repo("lf")
        self.write("a.txt", "x\n", cwd=repo)
        self.pg("add", ".", cwd=repo)
        self.pg("commit", "-qm", "first", cwd=repo)
        self.pg("config", "user.name", "Someone", cwd=repo)
        self.pg("branch", "other", cwd=repo)
        for rel in ("HEAD", "config", "refs/heads/main", "refs/heads/other"):
            with open(os.path.join(repo, ".git", *rel.split("/")), "rb") as f:
                self.assertNotIn(b"\r", f.read(), rel)


class UnsafeNames(GitTestCase):
    """A hostile repository must not be able to write into .git, however Windows spells it."""

    def test_names_that_windows_treats_as_dot_git_are_refused(self):
        from codehunter.errors import GitError
        from codehunter.repo import validate_path
        for name in (".git", ".GIT", ".git.", ".git ", ".git. .", "git~1", "GIT~1", ".git::$INDEX_ALLOCATION",
                     "dir/.git/hooks/post-checkout", "ok/../x"):
            with self.subTest(name=name), self.assertRaises(GitError):
                validate_path(name)
        for name in (".gitignore", ".github/workflows/ci.yml", "git.txt", "a/b/c.py", "gitignore"):
            with self.subTest(name=name):
                validate_path(name)


class SimulatedWindows(Twin):
    """Both tools run with core.filemode=false and core.symlinks=false: a clone-like checkout must be clean."""

    def setUp(self):
        super().setUp()
        for repo in (self.a, self.b):
            for key in ("filemode", "symlinks"):
                self.pg("config", f"core.{key}", "false", cwd=repo) if repo == self.a else \
                    self.git("config", f"core.{key}", "false", cwd=repo)

    def build_source(self):
        """A repository (made with real git on a POSIX filesystem) holding an executable and a symlink."""
        src = self.real_repo("source")
        self.write("run.sh", "#!/bin/sh\necho hi\n", cwd=src)
        self.write("plain.txt", "hello\n", cwd=src)
        os.symlink("plain.txt", os.path.join(src, "link"))
        self.git("add", ".", cwd=src)
        # Say "executable" to git itself: on a real Windows disk there is no executable bit for os.chmod to set,
        # and this test must hold on Windows too.
        self.git("update-index", "--chmod=+x", "run.sh", cwd=src)
        self.tick()
        self.git("commit", "-qm", "source", cwd=src)
        return src

    def checkout_into(self, tool, repo, src):
        """Copy the commit into `repo`'s object store through git's own plumbing, then check it out with `tool`."""
        pack = self.git("pack-objects", "--stdout", "--revs", cwd=src, input=b"HEAD\n").stdout
        self.git("index-pack", "--stdin", "--fix-thin", cwd=repo, input=pack)
        head = self.git("rev-parse", "HEAD", cwd=src).stdout.decode().strip()
        run = self.pg if tool == "codehunter" else self.git
        run("reset", "--hard", head, cwd=repo) if tool == "git" else self.pg("reset", "--hard", head, cwd=repo)

    def test_checkout_status_is_clean_and_modes_survive(self):
        src = self.build_source()
        self.checkout_into("codehunter", self.a, src)
        self.checkout_into("git", self.b, src)
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), "")
        self.assertEqual(self.seen(self.b, "status", "--porcelain"), "")
        for args in (("ls-files", "-s"),):
            self.assertEqual(self.seen(self.a, *args), self.seen(self.b, *args), " ".join(args))
        self.assertIn("100755", self.seen(self.a, "ls-files", "-s"))
        self.assertIn("120000", self.seen(self.a, "ls-files", "-s"))
        # without symlink support the link is an ordinary file holding the target path (as in git)
        self.assertFalse(os.path.islink(os.path.join(self.a, "link")))
        self.assertEqual(self.slurp(os.path.join(self.a, "link")), "plain.txt")

    def test_editing_a_file_is_still_noticed_and_keeps_its_recorded_mode(self):
        src = self.build_source()
        self.checkout_into("codehunter", self.a, src)
        self.checkout_into("git", self.b, src)
        self.put("run.sh", "#!/bin/sh\necho changed\n")
        self.put("link", "other.txt")
        self.assertEqual(self.seen(self.a, "status", "--porcelain"), self.seen(self.b, "status", "--porcelain"))
        self.both("add", ".")
        self.tick()
        self.both("commit", "-qm", "edit")
        self.assertEqual(self.seen(self.a, "rev-parse", "HEAD"), self.seen(self.b, "rev-parse", "HEAD"))
        self.assertEqual(self.seen(self.a, "ls-files", "-s"), self.seen(self.b, "ls-files", "-s"))
        self.assertFsckClean(cwd=self.a)

    def test_new_files_are_recorded_as_plain_files(self):
        self.put("new.sh", "#!/bin/sh\n")
        os.chmod(os.path.join(self.a, "new.sh"), 0o755)              # the bit is ignored, as on Windows
        os.chmod(os.path.join(self.b, "new.sh"), 0o755)
        self.both("add", ".")
        self.assertEqual(self.seen(self.a, "ls-files", "-s"), self.seen(self.b, "ls-files", "-s"))
        self.assertIn("100644", self.seen(self.a, "ls-files", "-s"))


class SymlinkFallback(GitTestCase):
    """core.symlinks says yes but the OS refuses (Windows without the privilege): fall back to a plain file."""

    def test_refused_symlink_becomes_a_file_holding_the_target(self):
        from unittest import mock

        from codehunter.repo import Repository
        repo_dir = self.pg_repo("fallback")
        repo = Repository(repo_dir)
        sha = repo.objects.write("blob", b"plain.txt")
        with mock.patch("os.symlink", side_effect=OSError("A required privilege is not held by the client")):
            repo.write_worktree_file("link", "120000", sha)
        self.assertFalse(os.path.islink(os.path.join(repo_dir, "link")))
        self.assertEqual(self.slurp(os.path.join(repo_dir, "link")), "plain.txt")


class ScriptMode(GitTestCase):
    """`python codehunter\\main.py ...` (how people on Windows naturally run it) must work from any folder."""

    def run_main(self, *argv, cwd, flags=()):
        import subprocess
        return subprocess.run([sys.executable, *flags, os.path.join(ROOT, "codehunter", "main.py"), *argv],
                              cwd=cwd, capture_output=True, env={**os.environ, "PYTHONPATH": ""})

    def test_runs_as_a_plain_script_from_anywhere(self):
        for flags in ((), ("-I",)):
            proc = self.run_main("--version", cwd=self.tmp, flags=flags)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(b"hunt version", proc.stdout)

    def test_runs_from_inside_the_package_folder_without_shadowing_the_standard_library(self):
        # codehunter/ contains bisect.py, config.py, index.py ... which must not replace the real modules
        proc = self.run_main("--version", cwd=os.path.join(ROOT, "codehunter"))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_a_whole_session_through_the_script(self):
        repo = os.path.join(self.tmp, "proj")
        os.makedirs(repo)
        self.write("a.txt", "hello\n", cwd=repo)
        for argv in (("init",), ("add", "."), ("commit", "-qm", "first"), ("log", "--oneline")):
            proc = self.run_main(*argv, cwd=repo)
            self.assertEqual(proc.returncode, 0, (argv, proc.stderr))
        self.assertIn(b"first", proc.stdout)

    def test_the_codecrafters_way_still_works(self):
        import subprocess
        proc = subprocess.run([sys.executable, "-m", "codehunter", "--version"], cwd=ROOT, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_windows_launcher_exists_with_crlf_endings(self):
        with open(os.path.join(ROOT, "bin", "hunt.cmd"), "rb") as f:
            data = f.read()
        self.assertIn(b"codehunter\\main.py", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))     # a .cmd file needs CRLF
