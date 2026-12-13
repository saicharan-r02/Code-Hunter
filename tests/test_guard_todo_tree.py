"""guard (secret scanning), todo and tree: behaviour pinned with hand-written expectations
(real git has no equivalents, so there is nothing to diff against)."""

import json
import os

from helpers import GitTestCase

AWS = "AKIAZ7XQ4NM2LPR5TVWB"                     # shaped like an AWS key id
PASSWORD = "Zk39!fjQ02xLmPq"


class ProjectCase(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()

    def commit(self, files, msg, author=None, extra=()):
        for rel, content in files.items():
            self.write(rel, content)
        self.pg("add", ".")
        self.tick()
        saved = dict(self.env)
        if author:
            self.env["GIT_AUTHOR_NAME"], self.env["GIT_AUTHOR_EMAIL"] = author, f"{author.lower()}@example.com"
        try:
            return self.pg("commit", "-qm", msg, *extra, check=False if extra else True)
        finally:
            self.env.clear()
            self.env.update(saved)

    def head(self):
        return self.pg_out("rev-parse", "HEAD").strip()


class GuardTests(ProjectCase):
    def test_commit_is_refused_when_it_adds_a_secret_and_nothing_is_recorded(self):
        self.commit({"ok.txt": "fine\n"}, "base")
        before = self.head()
        self.write("cfg.py", f'KEY = "{AWS}"\n')
        self.pg("add", ".")
        proc = self.pg("commit", "-qm", "oops", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("aws-access-key", proc.stderr.decode())
        self.assertIn("cfg.py:1", proc.stderr.decode())
        self.assertEqual(self.head(), before)                       # no commit was made
        self.assertEqual(self.pg_out("status", "--short").strip(), "A  cfg.py")   # and the file is still staged

    def test_the_whole_secret_is_never_printed(self):
        self.write("cfg.py", f'KEY = "{AWS}"\npassword = "{PASSWORD}"\n')
        self.pg("add", ".")
        for proc in (self.pg("guard", check=False), self.pg("commit", "-qm", "x", check=False)):
            text = proc.stdout.decode() + proc.stderr.decode()
            self.assertNotIn(AWS, text)
            self.assertNotIn(PASSWORD, text)
            self.assertIn("AKIA…", text)
            self.assertIn("Zk39…", text)

    def test_no_guard_flag_and_config_switch(self):
        self.write("cfg.py", f'KEY = "{AWS}"\n')
        self.pg("add", ".")
        self.pg("commit", "-qm", "deliberate", "--no-guard")
        self.write("cfg2.py", f'KEY = "{AWS}"\n')
        self.pg("add", ".")
        self.pg("config", "codehunter.guard", "off")
        self.pg("commit", "-qm", "switched off")

    def test_only_newly_added_lines_count(self):
        self.commit({"cfg.py": f'KEY = "{AWS}"\nother = 1\n'}, "old secret", extra=("--no-guard",))
        self.write("cfg.py", f'KEY = "{AWS}"\nother = 2\n')           # touches the file, not the secret line
        self.pg("add", ".")
        self.assertEqual(self.pg("guard").returncode, 0)
        self.pg("commit", "-qm", "edit nearby line")
        self.assertEqual(self.pg("guard", "--all", check=False).returncode, 1)   # but it is still in the tree

    def test_history_finds_a_secret_that_was_later_deleted(self):
        self.commit({"cfg.py": f'KEY = "{AWS}"\n'}, "leak", extra=("--no-guard",))
        leak = self.head()[:7]
        self.commit({"cfg.py": "KEY = os.environ['KEY']\n"}, "fix: stop hard-coding")
        self.assertEqual(self.pg("guard", "--all").returncode, 0)    # gone from the current files...
        proc = self.pg("guard", "--history", check=False)            # ...but not from history
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"commit {leak}", proc.stdout.decode())
        self.assertEqual(proc.stdout.decode().count("aws-access-key"), 1)

    def test_deliberate_allowances(self):
        self.write("a.py", f'KEY = "{AWS}"  # codehunter:allow\n')
        self.write("fixtures/b.txt", f"{AWS}\n")
        self.write("c.py", f'password = "{PASSWORD}"\n')
        self.write(".codehunterguard", "# generated fixtures\nfixtures/*\nrule:generic-secret\n")
        self.pg("add", ".")
        self.assertEqual(self.pg("guard").returncode, 0)

    def test_placeholders_and_environment_lookups_are_not_flagged(self):
        harmless = ('password = "changeme123"\npassword = os.environ["PW"]\napi_key = "your-api-key-here"\n'
                    'url = "https://user:pass@example.com/x"\nurl2 = "https://${USER}:${PW}@host/"\n'
                    'token = "<token>"\nsecret = "aaaaaaaaaaaa"\npassword = "short"\n'
                    'x = "1234567890"\n')
        self.write("ok.py", harmless)
        self.pg("add", ".")
        proc = self.pg("guard")
        self.assertIn("No secrets found", proc.stdout.decode())

    def test_each_recognised_format(self):
        samples = {
            "private-key": "-----BEGIN OPENSSH PRIVATE KEY-----\n",
            "github-token": "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
            "slack-token": "xoxb-123456789012-abcdefghijkl",
            "google-api-key": "AIza" + "SyA1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q",
            "stripe-key": "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
            "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij1234567890",
            "url-credentials": "postgres://admin:Xk93jf02mQz@db.internal:5432/app",
        }
        for rule, text in samples.items():
            with self.subTest(rule=rule):
                self.write("secret.txt", text + "\n")
                self.pg("add", ".")
                proc = self.pg("guard", check=False)
                self.assertEqual(proc.returncode, 1, proc.stdout.decode())
                self.assertIn(f"[{rule}]", proc.stdout.decode())

    def test_binary_files_are_skipped_and_amend_is_scanned(self):
        self.write("blob.bin", b"\0\0" + AWS.encode() + b"\0")
        self.commit({"ok.txt": "x\n"}, "add binary and text")
        self.write("ok.txt", f"{AWS}\n")
        self.pg("add", ".")
        self.assertNotEqual(self.pg("commit", "--amend", "-qm", "sneak it in", check=False).returncode, 0)


class TodoTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.commit({
            "app.py": "import os\n# TODO: handle empty input\nx = 1  # FIXME(sam): retry on timeout\n"
                      "s = 'TODO inside a string is not a comment'\nTODO_LIST = []\n",
            "web/main.js": "// HACK: works around a browser bug\n/* XXX remove after v2 */\nlet a = 1;\n",
            "notes.txt": "plain words TODO without any comment marker\n",
            "pkg.lock": "# TODO ignored lockfile\n",
        }, "initial", author="Alice")

    def test_lists_markers_in_comments_only(self):
        text = self.pg_out("todo")
        self.assertIn("app.py:2", text)
        self.assertIn("handle empty input", text)
        self.assertIn("FIXME(sam)", text)
        self.assertIn("retry on timeout", text)
        self.assertIn("web/main.js:1", text)
        self.assertIn("remove after v2", text)                       # trailing */ trimmed
        self.assertNotIn("*/", text)
        self.assertNotIn("inside a string", text)
        self.assertNotIn("TODO_LIST", text)
        self.assertNotIn("notes.txt", text)
        self.assertNotIn("pkg.lock", text)
        self.assertTrue(text.rstrip().endswith("4 items in 2 files: 1 TODO, 1 FIXME, 1 HACK, 1 XXX"), text)

    def test_json_tag_filter_paths_and_summary(self):
        items = json.loads(self.pg_out("todo", "--json"))
        self.assertEqual([(i["path"], i["line"], i["tag"], i["owner"]) for i in items],
                         [("app.py", 2, "TODO", ""), ("app.py", 3, "FIXME", "sam"),
                          ("web/main.js", 1, "HACK", ""), ("web/main.js", 2, "XXX", "")])
        only = json.loads(self.pg_out("todo", "--json", "--tag", "fixme"))
        self.assertEqual([i["tag"] for i in only], ["FIXME"])
        sub = json.loads(self.pg_out("todo", "--json", "web"))
        self.assertEqual({i["path"] for i in sub}, {"web/main.js"})
        summary = self.pg_out("todo", "--summary")
        self.assertIn("4 items in 2 files", summary)
        self.assertNotIn("handle empty input", summary)
        self.assertIn("   2  app.py", summary)

    def test_blame_names_the_author_and_flags_uncommitted_files(self):
        self.commit({"extra.py": "# TODO: second author's note\n"}, "more", author="Bob")
        self.env["CODEHUNTER_NOW"] = str(1_700_000_000 + 3600 * 3 + 86400 * 3)
        text = self.pg_out("todo", "--blame")
        self.assertIn("— Alice, 3 days ago", text)
        self.assertIn("— Bob, 3 days ago", text)
        self.write("app.py", self.slurp(os.path.join(self.work, "app.py")) + "# TODO: fresh and unsaved\n")
        text = self.pg_out("todo", "--blame")
        self.assertIn("uncommitted", text)                           # blame would be unreliable for an edited file
        blame_for_other = [l for l in text.splitlines() if l.startswith("extra.py")][0]
        self.assertIn("Bob", blame_for_other)

    def test_max_is_a_ci_gate(self):
        self.assertEqual(self.pg("todo", "--max", "4").returncode, 0)
        proc = self.pg("todo", "--max", "3", check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("limit is 3", proc.stderr.decode())

    def test_nothing_found_is_friendly(self):
        clean = self.pg_repo("clean")
        self.write("a.py", "x = 1\n", cwd=clean)
        self.pg("add", ".", cwd=clean)
        self.assertIn("No TODO/FIXME/HACK/XXX/BUG markers found.", self.pg_out("todo", cwd=clean))

    def test_untracked_files_are_not_scanned(self):
        self.write("scratch.py", "# TODO: not tracked yet\n")
        self.assertNotIn("scratch.py", self.pg_out("todo"))


class TreeTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.commit({"README.md": "hello\n", "src/app.py": "print(1)\n", "src/util/helpers.py": "x = 1\n",
                     "docs/guide.md": "g\n"}, "initial")

    def test_plain_tree(self):
        name = os.path.basename(self.work)
        expected = f"""{name}/
├── docs/  (1 file)
│   └── guide.md
├── src/  (2 files)
│   ├── util/  (1 file)
│   │   └── helpers.py
│   └── app.py
└── README.md

4 files
"""
        self.assertEqual(self.pg_out("tree"), expected)

    def test_depth_limit_sizes_and_status_markers(self):
        self.write("src/app.py", "print(1)\nprint(2)\n")                 # modified
        self.write("new.txt", "n\n")
        self.pg("add", "new.txt")                                          # staged add
        self.write("loose.txt", "u\n")                                     # untracked
        os.unlink(os.path.join(self.work, "README.md"))                    # deleted
        text = self.pg_out("tree", "--status", "-a")
        self.assertIn("app.py  M", text)
        self.assertIn("new.txt  A", text)
        self.assertIn("loose.txt  ?", text)
        self.assertIn("README.md  D", text)
        self.assertTrue(text.rstrip().endswith("6 files, 4 changed"), text)
        shallow = self.pg_out("tree", "-L", "1", "--sizes")
        self.assertIn("src/  (", shallow)
        self.assertNotIn("helpers.py", shallow)

    def test_subdirectory_view(self):
        text = self.pg_out("tree", "src")
        self.assertTrue(text.startswith("src/\n"))
        self.assertIn("helpers.py", text)
        self.assertNotIn("README.md", text)
        self.assertTrue(text.rstrip().endswith("2 files"))
