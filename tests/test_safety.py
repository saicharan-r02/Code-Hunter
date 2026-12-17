"""Hostile input: repositories crafted to write outside the work tree, and tricky ignore files."""

import os
import subprocess

from helpers import GitTestCase, ROOT, launcher
from codehunter.repo import Repository


class HostileTrees(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo("victim")
        self.write("ok.txt", "fine\n")
        self.pg("add", ".")
        self.pg("commit", "-m", "base")
        self.repo = Repository.discover(self.work)

    def evil_branch(self, name, entries):
        store = self.repo.objects
        raw = b"".join(m + b" " + n + b"\0" + bytes.fromhex(sha) for m, n, sha in entries)
        tree = store.write("tree", raw)
        commit = store.write("commit", f"tree {tree}\nauthor a <a@a> 1 +0000\n"
                                       f"committer a <a@a> 1 +0000\n\n{name}\n".encode())
        self.git("update-ref", f"refs/heads/{name}", commit)

    def test_switching_to_a_malicious_commit_is_refused_and_writes_nothing(self):
        blob = self.repo.objects.write("blob", b"PWNED\n")
        inner = self.repo.objects.write("tree", b"100644 ok.txt\0" + bytes.fromhex(blob))
        cases = {"dotdot": [(b"100644", b"..", blob)],
                 "dotgit": [(b"100644", b".git", blob)],
                 "traversal": [(b"100644", b"../../escaped.txt", blob)],
                 "dotgit-dir": [(b"40000", b".git", inner)]}
        for name, entries in cases.items():
            self.evil_branch(name, entries)
            proc = self.pg("switch", name, check=False)
            self.assertNotEqual(proc.returncode, 0, name)
            self.assertIn("unsafe path", proc.stderr.decode(), name)
            self.assertEqual(self.git_out("symbolic-ref", "HEAD").strip(), "refs/heads/main", name)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escaped.txt")))
        self.assertEqual(self.git_out("status", "--porcelain"), "")      # work tree and index untouched
        self.assertEqual(sorted(os.listdir(self.work)), [".git", "ok.txt"])

    def test_writing_through_a_symlinked_directory_is_refused(self):
        outside = self.new_dir("outside")
        os.symlink(outside, os.path.join(self.work, "linkdir"))
        blob = self.repo.objects.write("blob", b"nope\n")
        inner = self.repo.objects.write("tree", b"100644 pwn.txt\0" + bytes.fromhex(blob))
        self.evil_branch("symlinked", [(b"40000", b"linkdir", inner)])
        proc = self.pg("switch", "symlinked", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(os.listdir(outside), [])


class NestedIgnoreRules(GitTestCase):
    def test_nested_gitignore_files_match_git(self):
        self.work = self.real_repo("w")
        for rel, text in {".gitignore": "*.tmp\n!keep.tmp\n", "a/.gitignore": "local.txt\n/only-here\n",
                          "c/.gitignore": "!*.tmp\n"}.items():
            self.write(rel, text)
        for rel in ("x.tmp", "keep.tmp", "a/local.txt", "a/only-here", "a/b/only-here", "a/b/local.txt",
                    "a/y.tmp", "c/z.tmp", "c/other", "a/b/keep.tmp"):
            self.write(rel, "")
        expected = sorted(self.git_out("ls-files", "-o", "--exclude-standard").split())
        self.pg("add", "-A")
        self.assertEqual(sorted(self.pg_out("ls-files").split()), expected)


class ShadowingTests(GitTestCase):
    """A project's own files must never be mistaken for codehunter's code (codehunter.py, codehunter/, app.py, json.py ...)."""

    def test_projects_with_app_py_app_dir_and_stdlib_lookalikes_still_work(self):
        import subprocess
        work = self.new_dir("shadow")
        script = os.path.join(ROOT, "your_program.sh")
        launch = launcher(script)
        for rel, body in (("app.py", "raise SystemExit('wrong app was run')\n"),
                          ("json.py", "raise SystemExit('wrong json was imported')\n"),
                          ("zlib.py", "raise SystemExit('wrong zlib was imported')\n"),
                          ("codehunter.py", "raise SystemExit('wrong codehunter module')\n"),
                          ("codehunter/__init__.py", ""), ("codehunter/main.py", "raise SystemExit('wrong codehunter.main')\n")):
            self.write(rel, body, cwd=work)
        for start in (launch, launcher(os.path.join(ROOT, "bin", "hunt"))):
            proc = subprocess.run([*start, "init"], cwd=work, env=self.env, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode() + proc.stdout.decode())
        proc = subprocess.run([*launch, "add", "."], cwd=work, env=self.env, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertIn("app.py", subprocess.run([*launch, "ls-files"], cwd=work, env=self.env,
                                                capture_output=True).stdout.decode())
