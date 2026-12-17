"""hunt's own Git server (the part of `hunt serve` that hosts repositories like GitHub does).

hunt is the client in most of these tests; real git is the outside judge: it clones, pushes to and fsck-checks what the
server holds, which proves the protocol is Git's and the repositories are valid.
"""

import http.client
import json
import os
import sys
import threading
import unittest

from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter import hosting, server                                        # noqa: E402
from codehunter.errors import GitError                                        # noqa: E402
from codehunter.pack import write_pack                                        # noqa: E402
from codehunter.repo import Repository                                        # noqa: E402
from codehunter.settings import Settings                                      # noqa: E402

TOKEN = "t0ken-for-tests"


class HostFixture(GitTestCase):
    token = ""

    def setUp(self):
        super().setUp()
        saved = os.environ.get("CODEHUNTER_REPO_DIR")
        os.environ["CODEHUNTER_REPO_DIR"] = ".hunt"                # the server runs in this process: use the real default
        self.addCleanup(lambda: os.environ.__setitem__("CODEHUNTER_REPO_DIR", saved) if saved else os.environ.pop("CODEHUNTER_REPO_DIR", None))
        self.env["CODEHUNTER_REPO_DIR"] = ".hunt"
        self.hosted_dir = os.path.join(self.tmp, "hosted")
        self.env["CODEHUNTER_HOSTED_DIR"] = self.hosted_dir          # `hunt host ...` in a child process uses the same folder
        self.settings = Settings(home=os.path.join(self.tmp, "ch"), hosted_dir=self.hosted_dir,
                                 database_url="sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"),
                                 llm="offline", embeddings="hash", api_token=self.token, redis_url="redis://127.0.0.1:9/0")
        self.httpd = server.create_server("127.0.0.1", 0, self.settings)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.url = f"http://localhost:{self.port}"
        self.env["GIT_TERMINAL_PROMPT"] = "0"

    def project(self, name="demo", files=None):
        """A hunt project with one commit."""
        path = self.pg_repo(name)
        for rel, text in (files or {"a.py": "import os\nprint('hi')\n", "b.txt": "bee\n" * 50}).items():
            self.write(rel, text, cwd=path)
        self.pg("add", ".", cwd=path)
        self.tick()
        self.pg("commit", "-qm", "first", cwd=path)
        return path

    def server_repo(self, owner="Isai", name="demo") -> str:
        return os.path.join(self.hosted_dir, owner, name)

    def judge_fsck(self, owner="Isai", name="demo"):
        path = self.server_repo(owner, name)
        proc = self.git("--git-dir=.hunt", "fsck", "--full", "--strict", cwd=path, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        hdrs = dict(headers or {})
        hdrs.setdefault("Host", host or f"localhost:{self.port}")
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data


class RoundTripTests(HostFixture):
    def test_the_first_push_makes_the_repository_and_everything_round_trips(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        proc = self.pg("push", "-u", "origin", "main", cwd=demo)
        self.assertIn("* [new branch]      main -> main", proc.stderr.decode())
        self.assertTrue(os.path.isdir(os.path.join(self.server_repo(), ".hunt", "objects")))
        self.assertFalse(os.path.exists(os.path.join(self.server_repo(), ".git")))
        self.assertIn("up to date with 'origin/main'", self.pg_out("status", cwd=demo))

        self.write("c.txt", "see\n", cwd=demo)
        self.pg("add", ".", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", "second", cwd=demo)
        self.assertIn("..", self.pg("push", cwd=demo).stderr.decode())

        mine = os.path.join(self.tmp, "clone-hunt")
        self.pg("clone", f"{self.url}/Isai/demo", mine, cwd=self.tmp)
        self.assertEqual(self.pg_out("log", "--oneline", cwd=mine).split()[1::2], ["second", "first"])
        theirs = os.path.join(self.tmp, "clone-git")                  # the judge: real git clones it too
        self.git("clone", "-q", f"{self.url}/Isai/demo", theirs, cwd=self.tmp)
        self.assertEqual(self.git_out("log", "--format=%H", cwd=theirs), self.pg_out("log", "--format=%H", cwd=mine))
        self.assertEqual(self.slurp(os.path.join(theirs, "b.txt")), "bee\n" * 50)
        self.judge_fsck()

    def test_the_address_works_with_or_without_dot_git(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo.git", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        self.assertTrue(os.path.isdir(self.server_repo()))
        mine = os.path.join(self.tmp, "c")
        self.pg("clone", f"{self.url}/Isai/demo", mine, cwd=self.tmp)
        self.assertTrue(os.path.exists(os.path.join(mine, "a.py")))
        listed = self.pg_out("ls-remote", f"{self.url}/Isai/demo.git", cwd=self.tmp)
        self.assertIn("refs/heads/main", listed)

    def test_real_git_pushes_and_hunt_pulls_and_the_other_way_round(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        dev = os.path.join(self.tmp, "dev")
        self.git("clone", "-q", f"{self.url}/Isai/demo", dev, cwd=self.tmp)
        for round_ in range(3):                                         # several rounds: real git negotiates with "have" lines
            text = "".join(f"line {i} of round {round_}\n" for i in range(400))
            self.write("big.txt", text, cwd=dev)                        # a changing big file: real git sends deltas (thin packs)
            self.git("add", ".", cwd=dev)
            self.tick()
            self.git("commit", "-qm", f"git round {round_}", cwd=dev)
            self.git("push", "-q", "origin", "main", cwd=dev)
            self.pg("pull", cwd=demo)
            self.assertEqual(self.slurp(os.path.join(demo, "big.txt")), text)
            self.write("from_hunt.txt", f"{round_}\n", cwd=demo)
            self.pg("add", ".", cwd=demo)
            self.tick()
            self.pg("commit", "-qm", f"hunt round {round_}", cwd=demo)
            self.pg("push", cwd=demo)
            self.git("pull", "-q", "--no-rebase", "origin", "main", cwd=dev)
            self.assertEqual(self.slurp(os.path.join(dev, "from_hunt.txt")), f"{round_}\n")
        self.assertEqual(self.git_out("rev-parse", "HEAD", cwd=dev), self.pg_out("rev-parse", "HEAD", cwd=demo))
        self.judge_fsck()

    def test_a_big_push_that_real_git_sends_in_chunks(self):
        demo = os.path.join(self.tmp, "bigdev")
        self.git("init", "-q", "-b", "main", demo, cwd=self.tmp)
        blob = os.urandom(3 * 1024 * 1024)                              # random bytes do not compress: > http.postBuffer
        self.write("random.bin", blob, cwd=demo)
        self.git("add", ".", cwd=demo)
        self.git("commit", "-qm", "big", cwd=demo)
        self.git("push", "-q", f"{self.url}/Isai/big", "main", cwd=demo)
        mine = os.path.join(self.tmp, "bigclone")
        self.pg("clone", f"{self.url}/Isai/big", mine, cwd=self.tmp)
        self.assertEqual(self.slurp(os.path.join(mine, "random.bin"), "rb"), blob)
        self.judge_fsck("Isai", "big")

    def test_adopt_brings_a_hosted_repository_into_a_folder_with_the_same_files(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        other = self.new_dir("other")
        for rel in ("a.py", "b.txt"):
            with open(os.path.join(demo, rel), "rb") as f:
                self.write(rel, f.read(), cwd=other)
        said = self.pg("adopt", f"{self.url}/Isai/demo", cwd=other).stdout.decode()
        self.assertIn("2 same as that commit, 0 different, 0 missing", said)
        self.assertIn("up to date with 'origin/main'", self.pg_out("status", cwd=other))

    def test_tags_and_branches(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        self.pg("switch", "-c", "feature", cwd=demo)
        self.write("f.txt", "f\n", cwd=demo)
        self.pg("add", ".", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", "feature", cwd=demo)
        self.pg("tag", "v1", cwd=demo)
        self.pg("push", "origin", "feature", "v1", cwd=demo)
        heads = self.git_out("ls-remote", f"{self.url}/Isai/demo", cwd=self.tmp)
        self.assertIn("refs/heads/feature", heads)
        self.assertIn("refs/tags/v1", heads)
        self.pg("push", "origin", "--delete", "feature", cwd=demo)
        self.assertNotIn("refs/heads/feature", self.git_out("ls-remote", f"{self.url}/Isai/demo", cwd=self.tmp))
        moved = self.pg("push", "origin", "v1", cwd=demo, check=False)       # the same tag again: nothing to do
        self.assertEqual(moved.returncode, 0)
        self.judge_fsck()


class RulesTests(HostFixture):
    def test_history_is_never_rewritten_and_the_default_branch_cannot_be_deleted(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        before = self.git_out("--git-dir=.hunt", "rev-parse", "main", cwd=self.server_repo())
        other = os.path.join(self.tmp, "other")
        self.pg("clone", f"{self.url}/Isai/demo", other, cwd=self.tmp)
        self.write("x.txt", "x\n", cwd=other)
        self.pg("add", ".", cwd=other)
        self.tick()
        self.pg("commit", "-qm", "other", cwd=other)
        self.pg("push", cwd=other)
        self.write("y.txt", "y\n", cwd=demo)
        self.pg("add", ".", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", "diverged", cwd=demo)
        refused = self.pg("push", cwd=demo, check=False)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("fetch first", refused.stderr.decode())
        forced = self.pg("push", "--force", cwd=demo, check=False)
        self.assertEqual(forced.returncode, 1)
        self.assertIn("non-fast-forward: this server does not rewrite history", forced.stderr.decode())
        deleted = self.pg("push", "origin", "--delete", "main", cwd=demo, check=False)
        self.assertIn("refusing to delete the default branch", deleted.stderr.decode())
        after = self.git_out("--git-dir=.hunt", "rev-parse", "main", cwd=self.server_repo())
        self.assertNotEqual(before, after)                               # only the fast-forward from `other` got in
        self.assertEqual(after.strip(), self.pg_out("rev-parse", "HEAD", cwd=other).strip())

    def test_a_push_with_missing_objects_is_refused(self):
        hosted = hosting.HostedRepos(self.hosted_dir)
        repo = hosted.create("Isai", "broken")
        tree_sha = "1" * 40                                              # a tree that is not in the pack
        commit = (f"tree {tree_sha}\nauthor A <a@e> 1700000000 +0000\ncommitter A <a@e> 1700000000 +0000\n\nbroken\n").encode()
        sha = repo.objects.write("commit", commit) if False else None
        from codehunter.objects import hash_bytes
        sha = hash_bytes("commit", commit)
        pack = write_pack([("commit", commit)])
        body = hosting.pkt_line(f"{'0' * 40} {sha} refs/heads/main\0report-status") + b"0000" + pack
        reply, accepted = hosting.receive_pack(repo, body)
        self.assertIn(b"ng refs/heads/main missing object", reply)
        self.assertEqual(accepted, [])
        self.assertIsNone(Repository(hosted.path("Isai", "broken")).read_ref("refs/heads/main"))

    def test_a_damaged_pack_is_refused_and_changes_nothing(self):
        hosted = hosting.HostedRepos(self.hosted_dir)
        repo = hosted.create("Isai", "damaged")
        body = hosting.pkt_line(f"{'0' * 40} {'a' * 40} refs/heads/main\0report-status") + b"0000" + b"PACK" + b"\0" * 40
        reply, accepted = hosting.receive_pack(repo, body)
        self.assertIn(b"unpack ", reply)
        self.assertNotIn(b"unpack ok", reply)
        self.assertEqual(accepted, [])
        self.assertEqual(repo.list_refs("refs/"), {})

    def test_names_cannot_point_outside_the_hosting_folder(self):
        hosted = hosting.HostedRepos(self.hosted_dir)
        for owner, name in (("..", "x"), ("a", ".."), (".hidden", "x"), ("a/b", "c"), ("a", "b/c"), ("", "x"),
                            ("api", "x"), ("a", "con"), ("a", "x" * 65), ("a b", "c"), ("a", "x.lock"), ("a\\b", "c")):
            with self.assertRaises(GitError, msg=f"{owner!r}/{name!r}"):
                hosted.path(owner, name)
        for path in ("/..%2f..%2fetc/passwd/info/refs?service=git-upload-pack",
                     "/a/..%2f..%2fx/info/refs?service=git-receive-pack",
                     "/%2e%2e/x/info/refs?service=git-upload-pack"):
            status, _, _ = self.request("GET", path)
            self.assertIn(status, (400, 403, 404), path)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "etc")))

    def test_names_that_differ_only_in_capitals_count_as_the_same(self):
        hosted = hosting.HostedRepos(self.hosted_dir)
        hosted.create("Isai", "Demo")
        with self.assertRaises(GitError):
            hosted.create("isai", "demo")

    def test_only_git_requests_with_the_right_content_type_are_answered(self):
        self.pg("host", "create", "Isai/demo", cwd=self.tmp)
        status, _, _ = self.request("GET", "/Isai/demo/info/refs")                    # no service: the old "dumb" protocol
        self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/Isai/demo/git-receive-pack", b"0000", {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _, _ = self.request("POST", "/Isai/demo/git-receive-pack", b"0000",
                                    {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 415)
        status, headers, body = self.request("GET", "/Isai/demo/info/refs?service=git-upload-pack")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/x-git-upload-pack-advertisement")
        self.assertTrue(body.startswith(b"001e# service=git-upload-pack\n0000"))
        status, _, _ = self.request("GET", "/Isai/nothing/info/refs?service=git-upload-pack")
        self.assertEqual(status, 404)

    def test_another_host_name_is_refused_unless_it_was_allowed(self):
        status, _, _ = self.request("GET", "/Isai/x/info/refs?service=git-receive-pack", host="evil.example")
        self.assertEqual(status, 403)
        self.assertFalse(os.path.exists(os.path.join(self.hosted_dir, "Isai", "x")))

    def test_a_shallow_clone_gets_a_clear_message(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        proc = self.git("clone", "--depth", "1", f"{self.url}/Isai/demo", os.path.join(self.tmp, "shallow"), cwd=self.tmp, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("shallow", proc.stderr.decode())

    def test_the_first_branch_pushed_becomes_the_default(self):
        demo = self.project()
        self.pg("branch", "-m", "trunk", cwd=demo)
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "trunk", cwd=demo)
        info = hosting.HostedRepos(self.hosted_dir).describe("Isai", "demo")
        self.assertEqual(info["default_branch"], "trunk")
        mine = os.path.join(self.tmp, "c")
        self.pg("clone", f"{self.url}/Isai/demo", mine, cwd=self.tmp)
        self.assertIn("On branch trunk", self.pg_out("status", cwd=mine))


class TokenTests(HostFixture):
    token = TOKEN

    def test_nothing_is_served_or_created_without_the_token(self):
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        proc = self.pg("push", "-u", "origin", "main", cwd=demo, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("authentication required", proc.stderr.decode())
        self.assertFalse(os.path.exists(self.server_repo()))
        status, headers, _ = self.request("GET", "/Isai/demo/info/refs?service=git-receive-pack")
        self.assertEqual(status, 401)
        self.assertIn("Basic", headers["WWW-Authenticate"])
        wrong = self.pg("push", "-u", "origin", "main", cwd=demo, check=False)
        self.assertNotEqual(wrong.returncode, 0)

    def test_the_token_opens_hunt_and_real_git(self):
        demo = self.project()
        self.env["CODEHUNTER_TOKEN"] = TOKEN
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        self.env.pop("CODEHUNTER_TOKEN")
        bad = self.git("clone", "-q", f"http://me:wrong@localhost:{self.port}/Isai/demo", os.path.join(self.tmp, "bad"), cwd=self.tmp, check=False)
        self.assertNotEqual(bad.returncode, 0)
        good = os.path.join(self.tmp, "good")
        self.git("clone", "-q", f"http://me:{TOKEN}@localhost:{self.port}/Isai/demo", good, cwd=self.tmp)
        self.assertEqual(self.slurp(os.path.join(good, "a.py")), "import os\nprint('hi')\n")
        stored = self.slurp(os.path.join(demo, ".hunt", "config"))
        self.assertNotIn(TOKEN, stored)

    def test_the_list_of_repositories_needs_the_token_too(self):
        status, _, _ = self.request("GET", "/api/hosted")
        self.assertEqual(status, 401)
        status, _, body = self.request("GET", "/api/hosted", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["repos"], [])


class ApiAndCommandTests(HostFixture):
    def test_the_dashboard_api_lists_and_creates_repositories(self):
        status, _, body = self.request("POST", "/api/hosted", json.dumps({"owner": "Isai", "name": "shop"}).encode(),
                                       {"Content-Type": "application/json"})
        self.assertEqual(status, 201)
        self.assertTrue(json.loads(body)["empty"])
        status, _, body = self.request("POST", "/api/hosted", json.dumps({"owner": "..", "name": "x"}).encode(),
                                       {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("not a valid owner name", json.loads(body)["error"])
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/shop", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        data = json.loads(self.request("GET", "/api/hosted")[2])
        shop = data["repos"][0]
        self.assertEqual((shop["full_name"], shop["default_branch"], shop["empty"]), ("Isai/shop", "main", False))
        self.assertEqual(shop["branches"][0]["subject"], "first")
        self.assertEqual(data["pushes"][0]["repo"], "Isai/shop")
        self.assertEqual(data["pushes"][0]["ref"], "refs/heads/main")

    def test_hunt_host_list_create_delete(self):
        said = self.pg("host", "create", "Isai/demo", cwd=self.tmp).stdout.decode()
        self.assertIn("hunt remote add origin http://localhost:8765/Isai/demo", said)
        self.assertIn("Isai/demo", self.pg_out("host", "list", cwd=self.tmp))
        refused = self.pg("host", "delete", "Isai/demo", cwd=self.tmp, check=False)
        self.assertIn("--yes", refused.stderr.decode())
        self.assertTrue(os.path.isdir(self.server_repo()))
        self.pg("host", "delete", "Isai/demo", "--yes", cwd=self.tmp)
        self.assertFalse(os.path.exists(self.server_repo()))
        self.assertIn("No repositories yet", self.pg_out("host", "list", cwd=self.tmp))


if __name__ == "__main__":
    unittest.main()
