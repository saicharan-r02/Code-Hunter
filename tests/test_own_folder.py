"""hunt keeps its repository in its own ``.hunt`` folder and never reads, writes or lists a ``.git`` folder.

The other test files run in the compat mode (CODEHUNTER_REPO_DIR=.git) because they compare hunt with real git in one
folder. These tests run hunt the way a person runs it: default folder name, real git only as an outside judge
(``git --git-dir=.hunt ...``) and as the owner of a ``.git`` folder that must stay exactly as it was.
"""

import hashlib
import os
import shutil
import stat
import subprocess
import sys

from gitserver import GitHTTPServer
from helpers import LAUNCH, ROOT
from test_sync import SyncFixture


def fingerprint(folder):
    """Everything under ``folder``: folders, and for each file its bytes, mode and modification time."""
    seen = {}
    for here, dirs, names in os.walk(folder):
        for d in dirs:
            seen[os.path.relpath(os.path.join(here, d), folder) + "/"] = None
        for n in names:
            p = os.path.join(here, n)
            with open(p, "rb") as f:
                digest = hashlib.sha1(f.read()).hexdigest()
            st = os.lstat(p)
            seen[os.path.relpath(p, folder)] = (digest, stat.S_IMODE(st.st_mode), st.st_mtime_ns)
    return seen


class OwnFolderFixture(SyncFixture):
    def setUp(self):
        super().setUp()
        self.env["CODEHUNTER_REPO_DIR"] = ".hunt"
        self.env.pop("CODEHUNTER_TOKEN", None)

    def foreign_git_project(self, name="proj"):
        """A project that real git manages: files, a commit, and a .git folder hunt must leave alone."""
        path = self.real_repo(name)
        self.write("app.py", "print('hi')\n", cwd=path)
        self.write("lib/util.py", "X = 1\n", cwd=path)
        self.git("add", ".", cwd=path)
        self.git("commit", "-q", "-m", "made by real git", cwd=path)
        return path


class OwnFolderTests(OwnFolderFixture):
    def test_init_makes_a_hunt_folder_and_no_git_folder(self):
        path = self.new_dir("fresh")
        proc = self.pg("init", cwd=path)
        self.assertIn("Initialized empty hunt repository in", proc.stdout.decode())
        self.assertTrue(os.path.isfile(os.path.join(path, ".hunt", "HEAD")))
        self.assertFalse(os.path.exists(os.path.join(path, ".git")))
        self.assertIn("Reinitialized existing hunt repository", self.pg("init", cwd=path).stdout.decode())
        self.assertEqual(self.pg_out("rev-parse", "--git-dir", cwd=path).strip(), ".hunt")

    def test_everyday_commands_leave_a_foreign_git_folder_byte_for_byte_alone(self):
        path = self.foreign_git_project()
        before = fingerprint(os.path.join(path, ".git"))
        self.pg("init", cwd=path)
        self.pg("add", ".", cwd=path)
        self.pg("commit", "-qm", "first, by hunt", cwd=path)
        self.write("app.py", "print('hello')\n", cwd=path)
        self.write("notes.txt", "n\n", cwd=path)
        self.pg("add", "-A", cwd=path)
        self.pg("commit", "-qm", "second", cwd=path)
        self.pg("switch", "-c", "feature", cwd=path)
        self.write("f.txt", "f\n", cwd=path)
        self.pg("add", ".", cwd=path)
        self.pg("commit", "-qm", "on feature", cwd=path)
        self.pg("switch", "main", cwd=path)
        self.pg("merge", "feature", cwd=path)
        self.pg("tag", "v1", cwd=path)
        self.pg("stash", "list", cwd=path)
        self.pg("diff", "HEAD~1", "HEAD", cwd=path)
        self.pg("status", cwd=path)
        self.pg("clean", "-n", "-d", cwd=path)
        self.pg("reset", "--hard", "HEAD~1", cwd=path)
        self.pg("reflog", cwd=path)
        self.pg("scan", cwd=path)
        self.pg("grep", "hi", cwd=path, check=False)
        self.assertEqual(fingerprint(os.path.join(path, ".git")), before)
        tracked = set(self.pg_out("ls-files", cwd=path).split())
        self.assertTrue(tracked)
        self.assertFalse([t for t in tracked if t.startswith((".git", ".hunt"))], tracked)

    def test_a_project_with_only_a_git_folder_is_not_a_hunt_repository(self):
        path = self.foreign_git_project()
        before = fingerprint(os.path.join(path, ".git"))
        proc = self.pg("status", cwd=path, check=False)
        err = proc.stderr.decode()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not a hunt repository", err)
        self.assertIn("hunt does not use it and does not change it", err)
        self.assertIn("hunt adopt", err)
        self.assertEqual(fingerprint(os.path.join(path, ".git")), before)
        self.assertFalse(os.path.exists(os.path.join(path, ".hunt")))

    def test_real_git_can_still_read_a_hunt_repository(self):
        path = self.new_dir("readable")
        self.pg("init", cwd=path)
        self.write("a.txt", "a\n", cwd=path)
        self.pg("add", ".", cwd=path)
        self.pg("commit", "-qm", "one", cwd=path)
        self.write("b.txt", "b\n", cwd=path)
        self.pg("add", ".", cwd=path)
        self.pg("commit", "-qm", "two", cwd=path)
        self.git("--git-dir=.hunt", "fsck", "--strict", cwd=path)
        self.assertEqual(self.git_out("--git-dir=.hunt", "rev-parse", "HEAD", cwd=path),
                         self.pg_out("rev-parse", "HEAD", cwd=path))
        self.assertEqual(self.git_out("--git-dir=.hunt", "log", "--format=%s", cwd=path), "two\none\n")
        status = self.git_out("--git-dir=.hunt", "--work-tree=.", "status", "--porcelain", "-uno", cwd=path)
        self.assertEqual(status.strip(), "")

    def test_the_repository_folders_are_never_added_listed_or_checked_out(self):
        from codehunter.repo import GitError, is_dotgit, validate_path
        for name in (".git", ".GIT", ".hunt", ".Hunt", "hunt~1", "GIT~1", ".hunt.", ".hunt::$INDEX_ALLOCATION", ".hu‌nt"):
            self.assertTrue(is_dotgit(name), name)
            with self.assertRaises(GitError):
                validate_path(f"sub/{name}/config")
        self.assertFalse(is_dotgit(".huntignore"))
        self.assertFalse(is_dotgit(".github"))
        path = self.new_dir("walls")
        self.pg("init", cwd=path)
        self.write("keep.txt", "k\n", cwd=path)
        self.write("nested/.git/config", "[core]\n", cwd=path)       # a git folder inside a sub folder: not ours either
        self.write("nested/.hunt/HEAD", "x\n", cwd=path)
        self.write("nested/ok.txt", "ok\n", cwd=path)
        self.pg("add", ".", cwd=path)
        self.assertEqual(sorted(self.pg_out("ls-files", cwd=path).split()), ["keep.txt", "nested/ok.txt"])
        self.assertNotIn("nested", self.pg_out("status", "--short", cwd=path).replace("nested/ok.txt", ""))

    def test_hooks_and_state_files_live_in_the_hunt_folder(self):
        sys.path.insert(0, ROOT)
        from codehunter import hooks
        from codehunter.repo import Repository
        path = self.new_dir("hooks")
        self.pg("init", cwd=path)
        saved = os.environ.get("CODEHUNTER_REPO_DIR")
        os.environ["CODEHUNTER_REPO_DIR"] = ".hunt"
        try:
            self.assertEqual(hooks.hook_path(Repository(path)), os.path.join(path, ".hunt", "hooks", "post-commit"))
        finally:
            if saved is None:
                os.environ.pop("CODEHUNTER_REPO_DIR")
            else:
                os.environ["CODEHUNTER_REPO_DIR"] = saved

    def test_huntignore_is_read_after_gitignore(self):
        path = self.new_dir("ign")
        self.pg("init", cwd=path)
        self.write(".gitignore", "*.tmp\nbuild/\n", cwd=path)
        self.write(".huntignore", "*.log\n!keep.log\nsecret.txt\n!a.tmp\n", cwd=path)
        for name in ("x.tmp", "a.tmp", "y.log", "keep.log", "secret.txt", "build/o.bin", "main.py"):
            self.write(name, "z\n", cwd=path)
        self.pg("add", ".", cwd=path)
        self.assertEqual(sorted(self.pg_out("ls-files", cwd=path).split()),
                         [".gitignore", ".huntignore", "a.tmp", "keep.log", "main.py"])

    def test_global_settings_go_to_huntconfig_and_gitconfig_is_not_touched(self):
        home = self.env["HOME"]
        gitconfig = os.path.join(home, ".gitconfig")
        with open(gitconfig, "w") as f:
            f.write("[user]\n\tname = Real Git User\n\temail = real@example.com\n")
        before = fingerprint(home)
        self.pg("config", "--global", "user.name", "Hunt Person", cwd=self.tmp)
        self.pg("config", "--global", "user.email", "hunt@example.com", cwd=self.tmp)
        self.assertEqual(self.slurp(gitconfig), "[user]\n\tname = Real Git User\n\temail = real@example.com\n")
        self.assertTrue(os.path.isfile(os.path.join(home, ".huntconfig")))
        self.assertEqual(self.pg_out("config", "--global", "user.name", cwd=self.tmp).strip(), "Hunt Person")
        self.assertEqual(self.slurp(gitconfig), "[user]\n\tname = Real Git User\n\temail = real@example.com\n")
        self.assertNotEqual(before, fingerprint(home))               # .huntconfig is new, nothing else moved
        self.assertEqual({k for k in fingerprint(home) if k not in before}, {".huntconfig"})
        # the commit is signed with hunt's setting, never with the one from ~/.gitconfig
        for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(k)
        path = self.new_dir("ident")
        self.pg("init", cwd=path)
        self.write("a.txt", "a\n", cwd=path)
        self.pg("add", ".", cwd=path)
        proc = self.pg("commit", "-qm", "who", cwd=path)
        self.assertNotIn("CodeHunter User", proc.stderr.decode())
        self.assertIn("author Hunt Person <hunt@example.com>", self.pg_out("cat-file", "-p", "HEAD", cwd=path))

    def test_a_commit_with_no_name_says_how_to_set_one(self):
        for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(k)
        path = self.new_dir("anon")
        self.pg("init", cwd=path)
        self.write("a.txt", "a\n", cwd=path)
        self.pg("add", ".", cwd=path)
        proc = self.pg("commit", "-m", "who", cwd=path)
        self.assertIn('hunt config --global user.name "Your Name"', proc.stderr.decode())

    def test_only_hunt_and_git_are_accepted_as_the_folder_name(self):
        path = self.new_dir("bad")
        env = {**self.env, "CODEHUNTER_REPO_DIR": "somewhere"}
        proc = subprocess.run([sys.executable, "-c", LAUNCH, ROOT, "init"], cwd=path, env=env, capture_output=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("must be .hunt or .git", proc.stderr.decode())
        self.assertEqual(os.listdir(path), [])


class OwnFolderRemoteTests(OwnFolderFixture):
    def test_clone_fetch_and_push_round_trip_with_a_hunt_folder(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = os.path.join(self.tmp, "cloned")
            self.pg("clone", f"{srv.url}/origin.git", mine, cwd=self.tmp)
            self.assertTrue(os.path.isdir(os.path.join(mine, ".hunt", "objects")))
            self.assertFalse(os.path.exists(os.path.join(mine, ".git")))
            self.git("--git-dir=.hunt", "fsck", "--strict", cwd=mine)
            self.write("new.txt", "n\n", cwd=mine)
            self.pg("add", ".", cwd=mine)
            self.tick()
            self.pg("commit", "-qm", "from hunt", cwd=mine)
            self.pg("push", cwd=mine)
            self.assertEqual(self.git_out("log", "-1", "--format=%s", "main", cwd=self.bare), "from hunt\n")
            self.git("fsck", "--full", "--strict", cwd=self.bare)
            self.git("pull", "-q", "--rebase", "origin", "main", cwd=self.dev)
            self.dev_commit("more.txt", "m\n", "from the teammate")
            self.pg("pull", cwd=mine)
            self.assertTrue(os.path.exists(os.path.join(mine, "more.txt")))
            self.assertIn("up to date with 'origin/main'", self.pg_out("status", cwd=mine))


class ForeignGitFolderTests(OwnFolderFixture):
    """A project that real git manages (the main Code-Hunter folder) keeps its .git: hunt never uses it, however it is asked."""

    def setUp(self):
        super().setUp()
        self.env.pop("CODEHUNTER_REPO_DIR")                      # hunt's normal mode: no variable, no list

    def test_hunt_refuses_to_use_a_git_folder_and_leaves_it_alone(self):
        main = self.foreign_git_project("main-project")
        before = fingerprint(os.path.join(main, ".git"))
        said = self.pg("status", cwd=main, check=False)
        self.assertNotEqual(said.returncode, 0)
        text = said.stderr.decode()
        self.assertIn("There is a .git folder in", text)
        self.assertIn("hunt does not use it and does not change it", text)
        self.assertIn("use git there", text)
        self.assertNotIn("use-git", text)
        for args in (("log",), ("add", "."), ("commit", "-m", "x"), ("review",), ("remote", "-v")):
            self.assertNotEqual(self.pg(*args, cwd=main, check=False).returncode, 0, args)
        self.assertEqual(fingerprint(os.path.join(main, ".git")), before)
        self.assertFalse(os.path.exists(os.path.join(main, ".hunt")))

    def test_there_is_no_use_git_command(self):
        main = self.foreign_git_project("main-project")
        proc = self.pg("use-git", cwd=main, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("invalid choice", proc.stderr.decode())

    def test_an_old_use_git_list_is_ignored(self):
        main = self.foreign_git_project("main-project")
        home = self.new_dir("old-hunt-home")
        with open(os.path.join(home, "git-folders.txt"), "w") as f:      # what the fix6 version of hunt wrote
            f.write("# Folders where hunt uses the .git folder\n" + os.path.realpath(main) + "\n")
        self.env["CODEHUNTER_HOME"] = home
        before = fingerprint(os.path.join(main, ".git"))
        self.assertNotEqual(self.pg("status", cwd=main, check=False).returncode, 0)
        self.assertEqual(fingerprint(os.path.join(main, ".git")), before)

    def test_hunt_init_next_to_a_git_folder_never_touches_it(self):
        main = self.foreign_git_project("both")
        before = fingerprint(os.path.join(main, ".git"))
        self.pg("init", cwd=main)                                              # .hunt appears next to .git
        self.write("z.txt", "z\n", cwd=main)
        self.pg("add", ".", cwd=main)
        self.tick()
        self.pg("commit", "-qm", "made by hunt", cwd=main)
        staged = self.pg_out("ls-files", cwd=main).split()
        self.assertIn("z.txt", staged)
        self.assertFalse([p for p in staged if p.startswith((".hunt", ".git"))], staged)
        self.assertEqual(self.pg_out("log", "--format=%s", cwd=main).strip(), "made by hunt")
        self.assertEqual(self.git_out("log", "--format=%s", cwd=main).strip(), "made by real git")     # git sees only its own
        self.assertEqual(fingerprint(os.path.join(main, ".git")), before)


class RealGitStaysQuietTests(OwnFolderFixture):
    """Real git must not start its background maintenance in these tests. That job makes files such as
    objects/maintenance.lock appear in .git for a moment after a commit, and the byte-for-byte checks above
    failed on the macOS runner because of it (hunt had not touched the folder)."""

    def test_git_in_the_tests_has_background_maintenance_switched_off(self):
        path = self.foreign_git_project()
        self.assertEqual(self.git_out("config", "--get", "maintenance.auto", cwd=path).strip(), "false")
        self.assertEqual(self.git_out("config", "--get", "gc.auto", cwd=path).strip(), "0")
        self.assertFalse(os.path.exists(os.path.join(path, ".git", "objects", "maintenance.lock")))

    def test_the_throw_away_git_server_is_quiet_too(self):
        from gitserver import NO_BACKGROUND_WORK
        self.assertEqual(NO_BACKGROUND_WORK["GIT_CONFIG_COUNT"], str(len([k for k in NO_BACKGROUND_WORK if k.startswith("GIT_CONFIG_KEY_")])))
        self.assertIn("receive.autogc", NO_BACKGROUND_WORK.values())


class AdoptTests(OwnFolderFixture):
    def real_git_clone(self, srv, name="existing"):
        dest = os.path.join(self.tmp, name)
        self.git("clone", "-q", f"{srv.url}/origin.git", dest, cwd=self.tmp)
        return dest

    def test_adopt_starts_hunt_on_a_real_git_folder_without_touching_it(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.real_git_clone(srv)
            git_before = fingerprint(os.path.join(mine, ".git"))
            files_before = {k: v for k, v in fingerprint(mine).items() if not k.startswith(".git")}
            proc = self.pg("adopt", f"{srv.url}/origin.git", cwd=mine)
            said = proc.stdout.decode()
            self.assertIn("no .git folder was read or changed", said)
            self.assertIn("2 same as that commit, 0 different, 0 missing", said)
            self.assertTrue(os.path.isdir(os.path.join(mine, ".hunt", "objects")))
            self.assertEqual(fingerprint(os.path.join(mine, ".git")), git_before)
            self.assertEqual({k: v for k, v in fingerprint(mine).items() if not k.startswith((".git", ".hunt"))}, files_before)
            status = self.pg_out("status", cwd=mine)
            self.assertIn("On branch main", status)
            self.assertIn("up to date with 'origin/main'", status)
            self.assertIn("nothing to commit", status)
            self.assertEqual(self.pg_out("log", "--oneline", cwd=mine).split()[1:], ["initial"])
            self.assertEqual(self.pg_out("remote", "-v", cwd=mine).split()[:2], ["origin", f"{srv.url}/origin.git"])
            self.git("--git-dir=.hunt", "fsck", "--strict", cwd=mine)
            # work continues in hunt alone, and the push reaches the server
            self.write("after.txt", "x\n", cwd=mine)
            self.pg("add", ".", cwd=mine)
            self.tick()
            self.pg("commit", "-qm", "after adopt", cwd=mine)
            self.pg("push", cwd=mine)
            self.assertEqual(self.git_out("log", "-1", "--format=%s", "main", cwd=self.bare), "after adopt\n")
            self.git("fsck", "--full", "--strict", cwd=self.bare)
            self.assertEqual(fingerprint(os.path.join(mine, ".git")), git_before)

    def test_adopt_keeps_changed_files_and_reports_them(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.real_git_clone(srv)
            self.write("a.txt", "my edit\n", cwd=mine)
            os.unlink(os.path.join(mine, "big.txt"))
            self.write("brand_new.txt", "new\n", cwd=mine)
            said = self.pg("adopt", f"{srv.url}/origin.git", cwd=mine).stdout.decode()
            self.assertIn("0 same as that commit, 1 different, 1 missing", said)
            self.assertEqual(self.slurp(os.path.join(mine, "a.txt")), "my edit\n")
            self.assertFalse(os.path.exists(os.path.join(mine, "big.txt")))
            status = self.pg_out("status", cwd=mine)
            self.assertIn("modified:   a.txt", status)
            self.assertIn("deleted:    big.txt", status)
            self.assertIn("brand_new.txt", status)

    def test_adopt_refuses_when_hunt_already_lives_here_and_changes_nothing(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.real_git_clone(srv)
            self.pg("init", cwd=mine)
            before = fingerprint(os.path.join(mine, ".hunt"))
            proc = self.pg("adopt", f"{srv.url}/origin.git", cwd=mine, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("already has a hunt repository", proc.stderr.decode())
            self.assertEqual(fingerprint(os.path.join(mine, ".hunt")), before)

    def test_adopt_with_a_wrong_url_or_branch_leaves_nothing_behind(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.real_git_clone(srv)
            bad = self.pg("adopt", f"{srv.url}/nope.git", cwd=mine, check=False)
            self.assertNotEqual(bad.returncode, 0)
            self.assertFalse(os.path.exists(os.path.join(mine, ".hunt")))
            other = self.pg("adopt", f"{srv.url}/origin.git", "--branch", "nothing-like-it", cwd=mine, check=False)
            self.assertNotEqual(other.returncode, 0)
            self.assertIn("has no branch 'nothing-like-it'. It has: main", other.stderr.decode())
            self.assertFalse(os.path.exists(os.path.join(mine, ".hunt")))

    def test_adopt_an_empty_remote_is_refused_with_the_way_forward(self):
        empty = os.path.join(self.srv_root, "empty.git")
        self.git("init", "-q", "--bare", "-b", "main", empty, cwd=self.srv_root)
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.new_dir("blank")
            proc = self.pg("adopt", f"{srv.url}/empty.git", cwd=mine, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("hunt init, then hunt remote add origin", proc.stderr.decode())
            self.assertFalse(os.path.exists(os.path.join(mine, ".hunt")))

    def test_adopt_on_a_folder_with_no_git_at_all(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.new_dir("plain")
            shutil.copy(os.path.join(self.dev, "a.txt"), os.path.join(mine, "a.txt"))
            shutil.copy(os.path.join(self.dev, "big.txt"), os.path.join(mine, "big.txt"))
            self.pg("adopt", f"{srv.url}/origin.git", cwd=mine)
            self.assertIn("nothing to commit", self.pg_out("status", cwd=mine))
            self.assertFalse(os.path.exists(os.path.join(mine, ".git")))

    def test_the_stored_remote_url_never_holds_a_password(self):
        with GitHTTPServer(self.srv_root, self.env, require_auth=("codehunter", "s3cret")) as srv:
            mine = self.new_dir("secured")
            url = srv.url.replace("http://", "http://codehunter:s3cret@") + "/origin.git"
            self.pg("adopt", url, cwd=mine)
            config = self.slurp(os.path.join(mine, ".hunt", "config"))
            self.assertNotIn("s3cret", config)
            self.assertIn("url = " + srv.url + "/origin.git", config)
