"""push, verified from the *server's* point of view with real git."""

import os
import re

from gitserver import GitHTTPServer
from test_sync import SyncFixture


class PushTests(SyncFixture):
    def commit_local(self, repo, rel, content, msg):
        self.write(rel, content, cwd=repo)
        self.pg("add", ".", cwd=repo)
        self.tick()
        self.pg("commit", "-m", msg, cwd=repo)

    def assertRemoteHealthy(self):
        proc = self.git("fsck", "--full", "--strict", cwd=self.bare, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() + proc.stdout.decode())

    def test_push_new_commits_and_the_remote_stays_healthy(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.commit_local(mine, "new.txt", "hello\n", "first local")
            self.commit_local(mine, "sub/dir/deep.txt", "deep\n", "second local")
            proc = self.pg("push", cwd=mine)
            self.assertRegex(proc.stderr.decode(), r"[0-9a-f]{7}\.\.[0-9a-f]{7}\s+main -> main")
            self.assertEqual(self.git_out("rev-parse", "main", cwd=self.bare),
                             self.git_out("rev-parse", "HEAD", cwd=mine))
            self.assertRemoteHealthy()
            self.assertEqual(self.git_out("log", "--format=%s", "main", cwd=self.bare),
                             "second local\nfirst local\ninitial\n")
            self.assertIn("up to date with 'origin/main'", self.git_out("status", cwd=mine))
            # a brand-new real-git clone of the server sees exactly our tree
            check = os.path.join(self.tmp, "verify")
            self.git("clone", "-q", f"{srv.url}/origin.git", check, cwd=self.tmp)
            self.assertEqual(self.slurp(os.path.join(check, "sub/dir/deep.txt")), "deep\n")
            self.assertIn("Everything up-to-date", self.pg("push", cwd=mine).stderr.decode())

    def test_push_only_sends_what_the_remote_lacks(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.commit_local(mine, "one.txt", "x\n", "tiny")
            proc = self.pg("--explain", "push", cwd=mine)
            sent = int(re.search(r"packed (\d+) object", proc.stderr.decode()).group(1))
            self.assertEqual(sent, 3)                    # 1 commit + 1 root tree + 1 blob; not the big file again
            self.assertRemoteHealthy()

    def test_push_new_branch_with_upstream_then_pull_works_without_arguments(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.pg("switch", "-c", "feature", cwd=mine)
            self.commit_local(mine, "feat.txt", "f\n", "feature commit")
            proc = self.pg("push", "-u", "origin", "feature", cwd=mine)
            self.assertIn("[new branch]", proc.stderr.decode())
            self.assertIn("set up to track", proc.stderr.decode())
            self.assertEqual(self.git_out("rev-parse", "feature", cwd=self.bare),
                             self.git_out("rev-parse", "HEAD", cwd=mine))
            self.assertEqual(self.git_out("config", "branch.feature.merge", cwd=mine).strip(), "refs/heads/feature")
            self.assertRemoteHealthy()
            # a teammate adds a commit on that branch; plain `pull` follows the upstream we set
            self.git("fetch", "-q", "origin", cwd=self.dev)
            self.git("checkout", "-q", "-b", "feature", "origin/feature", cwd=self.dev)
            self.dev_commit("more.txt", "m\n", "teammate", branch="feature")
            self.pg("pull", cwd=mine)
            self.assertTrue(os.path.exists(os.path.join(mine, "more.txt")))

    def test_push_into_an_empty_remote_from_a_fresh_repo(self):
        empty = os.path.join(self.srv_root, "empty.git")
        self.git("init", "-q", "--bare", "-b", "main", empty, cwd=self.srv_root)
        with GitHTTPServer(self.srv_root, self.env) as srv:
            fresh = self.pg_repo("fresh")
            self.commit_local(fresh, "a.txt", "a\n", "root")
            self.commit_local(fresh, "b.txt", "b\n", "next")
            self.pg("remote", "add", "origin", f"{srv.url}/empty.git", cwd=fresh)
            self.pg("push", "origin", "main", cwd=fresh)
            self.assertEqual(self.git_out("rev-parse", "main", cwd=empty), self.git_out("rev-parse", "HEAD", cwd=fresh))
            self.assertEqual(self.git("fsck", "--full", "--strict", cwd=empty, check=False).returncode, 0)

    def test_push_a_history_with_merges(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.pg("switch", "-c", "topic", cwd=mine)
            self.commit_local(mine, "t.txt", "t\n", "topic work")
            self.pg("switch", "main", cwd=mine)
            self.commit_local(mine, "m.txt", "m\n", "main work")
            self.tick()
            self.pg("merge", "topic", cwd=mine)
            self.pg("push", cwd=mine)
            self.assertRemoteHealthy()
            self.assertEqual(len(self.git_out("log", "-1", "--format=%P", "main", cwd=self.bare).split()), 2)

    def test_tags_lightweight_and_annotated(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.pg("tag", "light", cwd=mine)
            self.pg("tag", "-m", "release notes", "v1", cwd=mine)
            self.pg("push", "--tags", cwd=mine)
            self.assertEqual(self.git_out("cat-file", "-t", "v1", cwd=self.bare).strip(), "tag")
            self.assertEqual(self.git_out("cat-file", "-t", "light", cwd=self.bare).strip(), "commit")
            self.assertIn("release notes", self.git_out("show", "-s", "v1", cwd=self.bare))
            self.assertRemoteHealthy()
            again = self.pg("push", "--tags", cwd=mine)
            self.assertIn("Everything up-to-date", again.stderr.decode())

    def test_moving_an_existing_tag_needs_force(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.pg("tag", "-m", "one", "v1", cwd=mine)
            self.pg("push", "--tags", cwd=mine)
            self.commit_local(mine, "moved.txt", "m\n", "move the tag past this")
            self.pg("tag", "-f", "-m", "two", "v1", cwd=mine)
            refused = self.pg("push", "--tags", cwd=mine, check=False)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("already exists", refused.stderr.decode())
            self.assertIn("one", self.git_out("show", "-s", "v1", cwd=self.bare))      # untouched
            forced = self.pg("push", "--force", "--tags", cwd=mine)
            self.assertIn("forced update", forced.stderr.decode())
            self.assertIn("two", self.git_out("show", "-s", "v1", cwd=self.bare))
            self.assertRemoteHealthy()

    def test_rejected_when_remote_has_work_we_never_fetched(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.dev_commit("theirs.txt", "t\n", "teammate got there first")
            self.commit_local(mine, "mine.txt", "m\n", "my work")
            before = self.git_out("rev-parse", "main", cwd=self.bare)
            proc = self.pg("push", cwd=mine, check=False)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[rejected]", proc.stderr.decode())
            self.assertIn("fetch first", proc.stderr.decode())
            self.assertEqual(self.git_out("rev-parse", "main", cwd=self.bare), before)   # untouched

    def test_non_fast_forward_after_fetch_then_force(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.dev_commit("theirs.txt", "t\n", "teammate")
            self.commit_local(mine, "mine.txt", "m\n", "my work")
            self.pg("fetch", cwd=mine)
            proc = self.pg("push", cwd=mine, check=False)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("non-fast-forward", proc.stderr.decode())
            forced = self.pg("push", "--force", cwd=mine)
            self.assertIn("forced update", forced.stderr.decode())
            self.assertEqual(self.git_out("rev-parse", "main", cwd=self.bare), self.git_out("rev-parse", "HEAD", cwd=mine))
            self.assertRemoteHealthy()

    def test_pull_then_push_resolves_a_rejection(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.dev_commit("theirs.txt", "t\n", "teammate")
            self.commit_local(mine, "mine.txt", "m\n", "my work")
            self.assertNotEqual(self.pg("push", cwd=mine, check=False).returncode, 0)
            self.pg("pull", cwd=mine)
            self.tick()
            self.pg("push", cwd=mine)
            self.assertEqual(self.git_out("rev-parse", "main", cwd=self.bare), self.git_out("rev-parse", "HEAD", cwd=mine))
            self.assertRemoteHealthy()

    def test_delete_remote_branch(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            self.git("push", "-q", "origin", "main:old-branch", cwd=self.dev)
            mine = self.clone(srv)
            self.assertIn("origin/old-branch", self.pg_out("branch", "-r", cwd=mine))
            proc = self.pg("push", "origin", "--delete", "old-branch", cwd=mine)
            self.assertIn("[deleted]", proc.stderr.decode())
            self.assertNotIn("old-branch", self.git_out("branch", cwd=self.bare))
            self.assertNotIn("origin/old-branch", self.pg_out("branch", "-r", cwd=mine))
            self.pg("push", "origin", ":main-copy-that-never-existed", cwd=mine, check=False)

    def test_refspec_forms_and_errors(self):
        with GitHTTPServer(self.srv_root, self.env) as srv:
            mine = self.clone(srv)
            self.commit_local(mine, "x.txt", "x\n", "x")
            self.pg("push", "origin", "main:release", cwd=mine)
            self.assertEqual(self.git_out("rev-parse", "release", cwd=self.bare), self.git_out("rev-parse", "HEAD", cwd=mine))
            proc = self.pg("push", "origin", "no-such-branch", cwd=mine, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("does not match any", proc.stderr.decode())

    def test_push_with_credentials_and_server_rejects_without(self):
        with GitHTTPServer(self.srv_root, self.env, require_auth=("alice", "s3cret")) as srv:
            host = srv.url[len("http://"):]
            mine = os.path.join(self.tmp, "m")
            self.pg("clone", f"http://alice:s3cret@{host}/origin.git", mine, cwd=self.tmp)
            self.commit_local(mine, "z.txt", "z\n", "authenticated")
            no_creds = self.pg("push", cwd=mine, check=False)
            self.assertNotEqual(no_creds.returncode, 0)
            self.assertIn("authentication required", no_creds.stderr.decode())
            self.pg("remote", "set-url", "origin", f"http://alice:s3cret@{host}/origin.git", cwd=mine)
            self.pg("push", cwd=mine)
            self.assertEqual(self.git_out("rev-parse", "main", cwd=self.bare), self.git_out("rev-parse", "HEAD", cwd=mine))
            self.assertNotIn("s3cret", self.pg("push", cwd=mine).stderr.decode())   # password never echoed

    def test_written_packs_are_valid_for_git_itself(self):
        """write_pack output must be accepted by `git index-pack --strict`, independent of any server."""
        import subprocess
        from codehunter.pack import write_pack
        work = self.real_repo("w")
        pack = write_pack([("blob", b"hello\n"), ("blob", b"x" * 100_000), ("blob", b"")])
        path = os.path.join(self.tmp, "t.pack")
        with open(path, "wb") as f:
            f.write(pack)
        proc = subprocess.run(["git", "index-pack", "--strict", path], cwd=work, env=self.env, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        listing = subprocess.run(["git", "verify-pack", "-v", path.replace(".pack", ".idx")], cwd=work,
                                 env=self.env, capture_output=True).stdout.decode()
        self.assertIn("ce013625030ba8dba906f756967f9e9ca394464a", listing)   # sha1 of "hello\n" blob
