"""remote / fetch / pull against git's own http-backend."""

import os
import re
import urllib.request

from gitserver import GitHTTPServer
from helpers import GitTestCase


class SyncFixture(GitTestCase):
    def setUp(self):
        super().setUp()
        self.srv_root = self.new_dir("srv")
        self.bare = os.path.join(self.srv_root, "origin.git")
        self.git("init", "-q", "--bare", "-b", "main", self.bare, cwd=self.srv_root)
        # a second developer working with real git, pushing straight to the bare repo
        self.dev = self.real_repo("dev")
        self.git("remote", "add", "origin", self.bare, cwd=self.dev)
        text = "".join(f"line {i}: filler text so the first pack is large\n" for i in range(2000))
        self.write("big.txt", text, cwd=self.dev)
        self.write("a.txt", "a\n", cwd=self.dev)
        self.git("add", ".", cwd=self.dev)
        self.git("commit", "-q", "-m", "initial", cwd=self.dev)
        self.git("push", "-q", "origin", "main", cwd=self.dev)

    def dev_commit(self, rel, content, msg, push=True, branch="main"):
        self.write(rel, content, cwd=self.dev)
        self.git("add", ".", cwd=self.dev)
        self.tick()
        self.git("commit", "-q", "-m", msg, cwd=self.dev)
        if push:
            self.git("push", "-q", "origin", branch, cwd=self.dev)

    def clone(self, srv, name="mine"):
        dest = os.path.join(self.tmp, name)
        self.pg("clone", f"{srv.url}/origin.git", dest, cwd=self.tmp)
        return dest


class FetchTests(SyncFixture):
    def test_fetch_brings_new_commits_branches_and_tags(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.dev_commit("b.txt", "b\n", "second")
            self.git("checkout", "-q", "-b", "feature", cwd=self.dev)
            self.dev_commit("f.txt", "f\n", "feature work", branch="feature")
            self.git("tag", "-a", "v1", "-m", "release", cwd=self.dev)
            self.git("push", "-q", "origin", "v1", cwd=self.dev)

            proc = self.pg("fetch", cwd=mine)
            report = proc.stderr.decode()
            self.assertIn("[new branch]", report)
            self.assertIn("feature -> origin/feature", report)
            self.assertIn("[new tag]", report)
            self.assertRegex(report, r"[0-9a-f]{7}\.\.[0-9a-f]{7}\s+main -> origin/main")
            for ref in ("refs/heads/main", "refs/heads/feature", "refs/tags/v1"):
                self.assertEqual(self.git_out("rev-parse", ref, cwd=self.bare),
                                 self.git_out("rev-parse", ref.replace("heads", "remotes/origin") if "heads" in ref else ref,
                                              cwd=mine), ref)
            self.assertFsckClean(mine)
            # the working branch is untouched until we merge
            self.assertEqual(self.git_out("rev-list", "--count", "HEAD", cwd=mine).strip(), "1")
            self.assertIn("behind 'origin/main' by 1 commit", self.pg_out("status", cwd=mine))
            # nothing new -> silent no-op
            again = self.pg("fetch", cwd=mine)
            self.assertEqual(again.stderr.decode(), "")

    def test_fetch_is_incremental(self):
        """The second fetch must not re-download the repository: we send 'have' lines."""
        with GitHTTPServer(self.srv_root, self.env) as srv:
            dest = os.path.join(self.tmp, "mine")
            first = self.pg("--explain", "clone", f"{srv.url}/origin.git", dest, cwd=self.tmp)
            big = int(re.search(r"received a ([\d,]+)-byte", first.stderr.decode()).group(1).replace(",", ""))
            self.dev_commit("b.txt", "tiny\n", "small change")
            second = self.pg("--explain", "fetch", cwd=dest)
            small = int(re.search(r"received a ([\d,]+)-byte", second.stderr.decode()).group(1).replace(",", ""))
            self.assertLess(small * 5, big, f"incremental pack {small}B vs full {big}B")
            self.assertFsckClean(dest)

    def test_fetch_prune_and_remote_management(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            self.git("push", "-q", "origin", "main:doomed", cwd=self.dev)
            mine = self.clone(srv)
            self.assertIn("origin/doomed", self.pg_out("branch", "-r", cwd=mine))
            self.git("push", "-q", "origin", ":doomed", cwd=self.dev)
            self.pg("fetch", cwd=mine)                           # no --prune: ref stays
            self.assertIn("origin/doomed", self.pg_out("branch", "-r", cwd=mine))
            self.pg("fetch", "--prune", cwd=mine)
            self.assertNotIn("origin/doomed", self.pg_out("branch", "-r", cwd=mine))

            # remote management, readable by real git
            self.assertEqual(self.pg_out("remote", cwd=mine), "origin\n")
            self.pg("remote", "add", "backup", "https://example.com/x.git", cwd=mine)
            self.assertEqual(self.pg_out("remote", "-v", cwd=mine), self.git_out("remote", "-v", cwd=mine))
            self.assertEqual(self.git_out("config", "remote.backup.fetch", cwd=mine).strip(),
                             "+refs/heads/*:refs/remotes/backup/*")
            self.pg("remote", "set-url", "backup", "https://example.org/y.git", cwd=mine)
            self.assertEqual(self.pg_out("remote", "get-url", "backup", cwd=mine).strip(), "https://example.org/y.git")
            self.assertNotEqual(self.pg("remote", "add", "backup", "x", cwd=mine, check=False).returncode, 0)
            self.pg("remote", "remove", "backup", cwd=mine)
            self.assertEqual(self.pg_out("remote", cwd=mine), "origin\n")

    def test_fetch_into_a_repo_created_with_remote_add(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            fresh = self.pg_repo("fresh")
            self.pg("remote", "add", "origin", f"{srv.url}/origin.git", cwd=fresh)
            self.pg("fetch", cwd=fresh)
            self.assertEqual(self.git_out("rev-parse", "origin/main", cwd=fresh),
                             self.git_out("rev-parse", "main", cwd=self.bare))
            self.assertFsckClean(fresh)

    def test_unknown_remote_is_a_clear_error(self):
        mine = self.pg_repo("m")
        proc = self.pg("fetch", "nowhere", cwd=mine, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("does not appear to be a git repository", proc.stderr.decode())


class PullTests(SyncFixture):
    def test_pull_fast_forwards(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.dev_commit("b.txt", "from dev\n", "dev commit")
            self.pg("pull", cwd=mine)
            self.assertEqual(self.slurp(os.path.join(mine, "b.txt")), "from dev\n")
            self.assertEqual(self.git_out("rev-parse", "HEAD", cwd=mine),
                             self.git_out("rev-parse", "main", cwd=self.bare))
            self.assertEqual(self.git_out("status", "--porcelain", cwd=mine), "")
            self.assertIn("Already up to date", self.pg_out("pull", cwd=mine))

    def test_pull_with_diverged_history_creates_a_merge_commit(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.write("mine.txt", "local\n", cwd=mine)
            self.pg("add", ".", cwd=mine)
            self.tick()
            self.pg("commit", "-m", "local work", cwd=mine)
            self.dev_commit("theirs.txt", "remote\n", "remote work")
            self.pg("pull", cwd=mine)
            self.assertEqual(len(self.git_out("log", "-1", "--format=%P", cwd=mine).split()), 2)
            self.assertTrue(os.path.exists(os.path.join(mine, "mine.txt")))
            self.assertTrue(os.path.exists(os.path.join(mine, "theirs.txt")))
            self.assertIn("remote-tracking branch 'origin/main'", self.git_out("log", "-1", "--format=%s", cwd=mine))
            self.assertFsckClean(mine)

    def test_ff_only_refuses_divergence(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.write("mine.txt", "local\n", cwd=mine)
            self.pg("add", ".", cwd=mine)
            self.tick()
            self.pg("commit", "-m", "local work", cwd=mine)
            self.dev_commit("theirs.txt", "remote\n", "remote work")
            before = self.git_out("rev-parse", "HEAD", cwd=mine)
            proc = self.pg("pull", "--ff-only", cwd=mine, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("fast-forward", proc.stderr.decode())
            self.assertEqual(self.git_out("rev-parse", "HEAD", cwd=mine), before)

    def test_pull_conflict_leaves_a_resumable_merge(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.write("a.txt", "local edit\n", cwd=mine)
            self.pg("add", ".", cwd=mine)
            self.tick()
            self.pg("commit", "-m", "local", cwd=mine)
            self.dev_commit("a.txt", "remote edit\n", "remote")
            proc = self.pg("pull", cwd=mine, check=False)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("CONFLICT", proc.stdout.decode())
            self.assertEqual(self.git_out("status", "--porcelain", cwd=mine), "UU a.txt\n")

    def test_pull_into_an_empty_repository(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            fresh = self.pg_repo("fresh")
            self.pg("remote", "add", "origin", f"{srv.url}/origin.git", cwd=fresh)
            self.pg("pull", "origin", "main", cwd=fresh)
            self.assertEqual(self.slurp(os.path.join(fresh, "a.txt")), "a\n")
            self.assertEqual(self.git_out("status", "--porcelain", cwd=fresh), "")

    def test_pull_without_tracking_info_explains_itself(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            fresh = self.pg_repo("fresh")
            self.pg("remote", "add", "origin", f"{srv.url}/origin.git", cwd=fresh)
            proc = self.pg("pull", cwd=fresh, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("tracking information", proc.stderr.decode())


class CredentialTests(SyncFixture):
    def test_credentials_in_url_work_and_are_not_stored(self):
        with GitHTTPServer(self.srv_root, self.env, require_auth=("alice", "s3cret")) as srv:
            bad = self.pg("clone", f"{srv.url}/origin.git", os.path.join(self.tmp, "x"), cwd=self.tmp, check=False)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("authentication required", bad.stderr.decode())
            wrong = self.pg("clone", f"http://alice:nope@{srv.url[7:]}/origin.git",
                            os.path.join(self.tmp, "y"), cwd=self.tmp, check=False)
            self.assertNotEqual(wrong.returncode, 0)

            dest = os.path.join(self.tmp, "ok")
            self.pg("clone", f"http://alice:s3cret@{srv.url[7:]}/origin.git", dest, cwd=self.tmp)
            self.assertEqual(self.git_out("config", "remote.origin.url", cwd=dest).strip(), f"{srv.url}/origin.git")
            self.assertNotIn("s3cret", self.slurp(os.path.join(dest, ".git", "config")))
            # later fetches need the credentials again (we never saved them) ...
            self.assertNotEqual(self.pg("fetch", cwd=dest, check=False).returncode, 0)
            # ... which a token in the environment supplies
            self.env["CODEHUNTER_TOKEN"] = "s3cret"
            self.env["CODEHUNTER_USERNAME_HINT"] = "unused"
            srv.require_auth = ("codehunter", "s3cret")
            self.pg("fetch", cwd=dest)

    def test_credentials_are_not_forwarded_to_another_host(self):
        from codehunter.transport import _KeepAuthOnSameHost
        handler = _KeepAuthOnSameHost()
        req = urllib.request.Request("https://a.example/x/info/refs", headers={"Authorization": "Basic abc"})
        same = handler.redirect_request(req, None, 301, "m", {}, "https://a.example/x.git/info/refs")
        other = handler.redirect_request(req, None, 301, "m", {}, "https://evil.example/x.git/info/refs")
        self.assertEqual(same.get_header("Authorization"), "Basic abc")
        self.assertIsNone(other.get_header("Authorization"))
