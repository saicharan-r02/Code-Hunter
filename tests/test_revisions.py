"""Revision syntax (HEAD~2, v1^{tree}, HEAD:path, ...) must give exactly git's answers."""


from helpers import GitTestCase


class RevisionTests(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.real_repo("w")
        self.write("README.md", "r\n")
        self.write("src/app/main.py", "m\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "one")
        self.git("tag", "light")
        self.tick()
        self.write("src/app/main.py", "m2\n")
        self.git("commit", "-q", "-am", "two")
        self.git("tag", "-a", "annotated", "-m", "annotated tag")
        self.git("checkout", "-q", "-b", "side", "HEAD~1")
        self.write("side.txt", "s\n")
        self.git("add", ".")
        self.tick()
        self.git("commit", "-q", "-m", "side")
        self.git("checkout", "-q", "main")
        self.tick()
        self.git("merge", "-q", "--no-ff", "-m", "merge", "side")

    def test_specs_match_git(self):
        short = self.git_out("rev-parse", "--short", "HEAD").strip()
        specs = ["HEAD", "main", "side", "light", "annotated", "HEAD~1", "HEAD~2", "HEAD^", "HEAD^1",
                 "HEAD^2", "HEAD^0", "HEAD~1^2", "HEAD^2~1", "annotated^{}", "annotated^{commit}",
                 "annotated^{tree}", "HEAD^{tree}", "HEAD^{commit}", "light^{tree}", "main^{tree}",
                 "HEAD:README.md", "HEAD:src", "HEAD:src/app/main.py", "HEAD~1:src/app/main.py",
                 "HEAD^2:side.txt", "annotated:src/app/main.py", "light:README.md", short,
                 "HEAD:", "annotated^{tag}", "HEAD:src/app/main.py^{blob}"]
        for spec in specs:
            mine = self.pg("rev-parse", spec, check=False)
            theirs = self.git("rev-parse", spec, check=False)
            self.assertEqual(mine.returncode == 0, theirs.returncode == 0, f"`rev-parse {spec}` verdict")
            if theirs.returncode == 0:      # (on failure git echoes the bad argument; we needn't)
                self.assertEqual(mine.stdout, theirs.stdout, f"`rev-parse {spec}`")

    def test_bad_specs_fail_loudly_instead_of_guessing(self):
        for spec in ("HEAD:nope.txt", "HEAD^3", "HEAD~99", "nonexistent", "HEAD^{blob}", "HEAD^{wat}",
                     "HEAD^x", "light^{tag}"):
            self.assertNotEqual(self.pg("rev-parse", spec, check=False).returncode, 0, spec)

    def test_cat_file_and_show_accept_rev_path(self):
        self.assertEqual(self.pg("cat-file", "-p", "HEAD~2:src/app/main.py").stdout, b"m\n")   # commit "one"
        self.assertEqual(self.pg("cat-file", "-p", "HEAD~1:src/app/main.py").stdout, b"m2\n")  # commit "two"
        self.assertEqual(self.pg("cat-file", "-t", "HEAD:src").stdout, b"tree\n")
        self.assertEqual(self.pg_out("ls-tree", "--name-only", "HEAD:src"), "app\n")
        self.assertSameOutput(("show", "HEAD:README.md"))
