import json
import os
import shutil
import threading
import unittest
from unittest import mock

from test_hosting import HostFixture, TOKEN

from codehunter import browse, server                                        # noqa: E402  (test_hosting set the path)
from codehunter.settings import Settings                                     # noqa: E402

APP = "def total(rows):\n    return sum(rows)\n\n\nprint(total([1, 2]))\n"
APP_BAD = "import os\n\n\ndef total(rows):\n    spare = 0\n    return sum(rows)\n\n\nprint(total([1, 2]))\n"


class Browsing(HostFixture):
    def publish(self, files=None):
        demo = self.project(files=files or {"app.py": APP, "README.md": "# Demo\n\nHello.\n", "src/util.py": "X = 1\n"})
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        return demo

    def change(self, demo, files, message, delete=()):
        for rel, text in files.items():
            self.write(rel, text, cwd=demo)
        for rel in delete:
            os.remove(os.path.join(demo, rel))
        self.pg("add", "-A", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", message, cwd=demo)
        self.pg("push", cwd=demo)

    def view(self, what, expect=200, **query):
        from urllib.parse import urlencode
        status, _, body = self.request("GET", f"/api/hosted/Isai/demo/{what}?{urlencode(query)}")
        self.assertEqual(status, expect, body)
        return json.loads(body)

    def judge(self, *args) -> str:
        return self.git("--git-dir=.hunt", *args, cwd=self.server_repo()).stdout.decode()


class TreeAndFileTests(Browsing):
    def test_a_folder_lists_directories_first_with_the_commit_that_changed_each_entry(self):
        demo = self.publish()
        self.change(demo, {"src/util.py": "X = 2\n"}, "change util")
        top = self.view("tree")
        self.assertEqual(top["ref"], "main")
        self.assertEqual([(e["name"], e["type"]) for e in top["entries"]], [("src", "folder"), ("app.py", "file"), ("README.md", "file")])
        last = {e["name"]: e["last"]["subject"] for e in top["entries"]}
        self.assertEqual(last, {"src": "change util", "app.py": "first", "README.md": "first"})
        self.assertEqual(top["readme"]["name"], "README.md")
        self.assertIn("Hello.", top["readme"]["text"])
        self.assertEqual(top["commit"]["subject"], "change util")
        inside = self.view("tree", path="src")
        self.assertEqual([e["name"] for e in inside["entries"]], ["util.py"])
        self.assertIsNone(inside["readme"])

    def test_a_file_shows_its_text_and_what_the_checks_found(self):
        self.publish({"app.py": APP_BAD})
        got = self.view("file", path="app.py")
        self.assertEqual(got["text"], APP_BAD)
        self.assertTrue(got["checked"])
        self.assertEqual([(f["kind"], f["name"], f["line"]) for f in got["findings"]],
                         [("unused-import", "os", 1), ("unused-variable", "spare", 5)])

    def test_a_python_file_that_does_not_parse_says_so(self):
        self.publish({"broken.py": "def (:\n"})
        self.assertEqual([f["kind"] for f in self.view("file", path="broken.py")["findings"]], ["syntax-error"])

    def test_binary_and_very_big_files(self):
        demo = self.publish()
        with open(os.path.join(demo, "blob.bin"), "wb") as f:
            f.write(b"\0\1\2" * 100)
        self.change(demo, {"big.txt": "x" * (browse.MAX_VIEW_BYTES + 10) + "\n"}, "two files")
        binary = self.view("file", path="blob.bin")
        self.assertEqual((binary["binary"], binary["text"], binary["size"]), (True, "", 300))
        big = self.view("file", path="big.txt")
        self.assertTrue(big["truncated"])
        self.assertEqual(len(big["text"]), browse.MAX_VIEW_BYTES)

    def test_branches_tags_and_commit_ids_can_all_be_opened(self):
        demo = self.publish()
        self.pg("tag", "v1", cwd=demo)
        self.pg("switch", "-c", "feature/x", cwd=demo)
        self.write("app.py", "print('branch')\n", cwd=demo)
        self.pg("add", ".", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", "on a branch", cwd=demo)
        self.pg("push", "-u", "origin", "feature/x", cwd=demo)
        self.pg("push", "origin", "v1", cwd=demo)
        self.assertEqual(self.view("file", path="app.py", ref="feature/x")["text"], "print('branch')\n")
        self.assertEqual(self.view("file", path="app.py", ref="v1")["text"], APP)
        first = self.view("tree", ref="v1")["commit"]["sha"]
        self.assertEqual(self.view("tree", ref=first)["ref"], first[:7])
        self.assertEqual(self.view("tree")["ref"], "main")

    def test_what_is_not_there_is_404_and_names_cannot_leave_the_repository(self):
        self.publish()
        for what, query in (("tree", {"ref": "nope"}), ("tree", {"path": "nope"}), ("tree", {"path": ".."}),
                            ("file", {"path": "src"}), ("file", {"path": "../HEAD"}), ("file", {"path": "app.py/x"}),
                            ("file", {}), ("commit", {}), ("commit", {"sha": "0" * 40})):
            self.assertIn("error", self.view(what, expect=404, **query), (what, query))
        status, _, _ = self.request("GET", "/api/hosted/Isai/missing/tree")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", "/api/hosted/..%2F../demo/tree")
        self.assertEqual(status, 404)

    def test_an_empty_repository_says_it_is_empty(self):
        self.request("POST", "/api/hosted", body=json.dumps({"owner": "Isai", "name": "demo"}),
                     headers={"Content-Type": "application/json"})
        self.assertIn("empty", self.view("tree", expect=404)["error"])


class MapTests(Browsing):
    def test_every_file_with_its_length_its_problems_and_what_the_commit_changed(self):
        demo = self.publish({"app.py": APP, "src/util.py": "X = 1\n", "old.txt": "bye\n"})
        with open(os.path.join(demo, "blob.bin"), "wb") as f:
            f.write(b"\0\1" * 50)
        self.change(demo, {"app.py": APP_BAD, "new.txt": "no newline at the end"}, "second", delete=["old.txt"])
        got = self.view("map")
        files = {f["path"]: f for f in got["files"]}
        self.assertEqual(sorted(files), ["app.py", "blob.bin", "new.txt", "src/util.py"])
        self.assertEqual({p: f["lines"] for p, f in files.items()},
                         {"app.py": APP_BAD.count("\n"), "blob.bin": 0, "new.txt": 1, "src/util.py": 1})
        self.assertEqual({p: f["changed"] for p, f in files.items()},
                         {"app.py": "changed", "blob.bin": "added", "new.txt": "added", "src/util.py": ""})
        self.assertEqual(files["app.py"]["findings"], {"unused-import": 1, "unused-variable": 1})
        self.assertEqual(files["src/util.py"]["findings"], {})
        self.assertEqual((got["removed"], got["total"], got["checked"]), (["old.txt"], 4, True))
        self.assertEqual(files["app.py"]["object"], self.judge("rev-parse", "main:app.py").strip()[:7])

    def test_an_older_commit_can_be_mapped_and_a_big_project_is_cut(self):
        demo = self.publish()
        first = self.view("tree")["commit"]["sha"]
        self.change(demo, {"app.py": APP_BAD}, "second")
        old = self.view("map", ref=first)
        self.assertEqual([f["findings"] for f in old["files"] if f["path"] == "app.py"], [{}])
        with mock.patch.object(browse, "MAX_MAP_FILES", 2):
            cut = self.view("map")
        self.assertEqual((len(cut["files"]), cut["total"]), (2, 3))


class HistoryTests(Browsing):
    def test_history_is_in_the_order_git_log_gives_and_comes_in_pages(self):
        demo = self.publish()
        self.pg("switch", "-c", "side", cwd=demo)
        self.write("side.txt", "s\n", cwd=demo)
        self.pg("add", ".", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", "side work", cwd=demo)
        self.pg("switch", "main", cwd=demo)
        self.write("main.txt", "m\n", cwd=demo)
        self.pg("add", ".", cwd=demo)
        self.tick()
        self.pg("commit", "-qm", "main work", cwd=demo)
        self.tick()
        self.pg("merge", "side", "-m", "merge side", cwd=demo)
        self.pg("push", cwd=demo)
        for n in range(4):
            self.change(demo, {"n.txt": f"{n}\n"}, f"step {n}")
        with mock.patch.object(browse, "PAGE_SIZE", 3):
            seen, skip = [], 0
            while skip is not None:
                page = self.view("commits", skip=skip)
                self.assertLessEqual(len(page["commits"]), 3)
                seen += [c["sha"] for c in page["commits"]]
                skip = page["next"]
        self.assertEqual(seen, self.judge("log", "--format=%H", "main").split())

    def test_one_commit_shows_its_files_lines_and_the_problems_it_added_and_fixed(self):
        demo = self.publish()
        self.change(demo, {"app.py": APP_BAD, "new.txt": "one\ntwo\n"}, "add problems\n\nA longer note.", delete=["src/util.py"])
        sha = self.view("tree")["commit"]["sha"]
        got = self.view("commit", sha=sha)
        self.assertEqual(got["message"], "add problems\n\nA longer note.")
        self.assertEqual([(f["path"], f["status"]) for f in got["files"]],
                         [("app.py", "changed"), ("new.txt", "added"), ("src/util.py", "deleted")])
        ours = {f["path"]: (f["added"], f["removed"]) for f in got["files"]}
        judged = {line.split("\t")[2]: (int(line.split("\t")[0]), int(line.split("\t")[1]))
                  for line in self.judge("show", "--numstat", "--format=", "--no-renames", sha).strip().splitlines()}
        self.assertEqual(ours, judged)
        plus = [l for l in got["files"][0]["hunks"][0]["lines"] if l["t"] == "+"]
        self.assertEqual((plus[0]["text"], plus[0]["new"], plus[0]["old"]), ("import os", 1, None))
        self.assertEqual(sorted(f["name"] for f in got["introduced"]), ["os", "spare"])
        self.assertEqual(got["fixed"], [])

        self.change(demo, {"app.py": "# moved down a line\n" + APP}, "fix problems")
        fixed = self.view("commit", sha=self.view("tree")["commit"]["sha"])
        self.assertEqual(sorted(f["name"] for f in fixed["fixed"]), ["os", "spare"])
        self.assertEqual(fixed["introduced"], [])

    def test_removing_the_last_caller_is_reported_even_though_the_function_file_did_not_change(self):
        demo = self.publish({"lib.py": "def _helper():\n    return 1\n", "run.py": "from lib import _helper\nprint(_helper())\n"})
        self.change(demo, {"run.py": "print(1)\n"}, "stop calling it")
        got = self.view("commit", sha=self.view("tree")["commit"]["sha"])
        self.assertEqual([(f["kind"], f["path"]) for f in got["introduced"]], [("dead-function", "lib.py")])

    def test_the_first_commit_has_no_parent(self):
        self.publish()
        got = self.view("commit", sha=self.view("tree")["commit"]["sha"])
        self.assertEqual(got["parents"], [])
        self.assertEqual({f["status"] for f in got["files"]}, {"added"})

    def test_a_project_too_big_to_check_is_still_shown(self):
        self.publish({"app.py": APP_BAD})
        browse._checks.clear()
        with mock.patch.object(browse, "MAX_CHECK_FILES", 0):
            got = self.view("file", path="app.py")
        browse._checks.clear()
        self.assertEqual((got["checked"], got["findings"], got["text"]), (False, [], APP_BAD))


class RemoveTests(Browsing):
    def post(self, path, data, expect=200, headers=None):
        status, _, body = self.request("POST", path, json.dumps(data).encode(),
                                       {"Content-Type": "application/json", **(headers or {})})
        self.assertEqual(status, expect, body)
        return json.loads(body)

    def names(self):
        return [r["full_name"] for r in json.loads(self.request("GET", "/api/hosted")[2])["repos"]]

    def test_a_repository_is_deleted_only_when_its_name_is_spelled_out(self):
        demo = self.publish()
        path = "/api/hosted/Isai/demo/delete"
        self.post(path, {}, expect=400)
        self.post(path, {"confirm": "Isai/other"}, expect=400)
        self.assertEqual(self.names(), ["Isai/demo"])
        real_rmtree = shutil.rmtree
        modes = []

        def watch(folder, *args, **kw):
            # Windows cannot delete read-only files, and git objects are stored read-only
            modes.extend(os.stat(os.path.join(base, f)).st_mode & 0o200 for base, _, files in os.walk(folder) for f in files)
            real_rmtree(folder, *args, **kw)

        with mock.patch("codehunter.hosting.shutil.rmtree", watch):
            self.assertEqual(self.post(path, {"confirm": "Isai/demo"}), {"deleted": "Isai/demo"})
        self.assertTrue(modes and all(modes))
        self.assertEqual(self.names(), [])
        self.assertTrue(os.path.isfile(os.path.join(demo, "app.py")))              # the project folder is not touched
        self.post(path, {"confirm": "Isai/demo"}, expect=400)                       # already gone

    def test_another_page_or_a_made_up_name_cannot_delete(self):
        self.publish()
        status, _, _ = self.request("POST", "/api/hosted/Isai/demo/delete", b'{"confirm": "Isai/demo"}',
                                    {"Content-Type": "text/plain"})       # what a form on another site could send
        self.assertEqual(status, 415)
        self.post("/api/hosted/..%2F../demo/delete", {"confirm": "../../demo"}, expect=400)
        self.post("/api/hosted/Isai/../delete", {"confirm": "Isai/.."}, expect=400)
        self.assertEqual(self.names(), ["Isai/demo"])

    def test_forgetting_a_reviewed_project_keeps_its_files(self):
        folder = self.project()
        store = server.Api(self.settings).rt.store
        store.register_repo("abc123", folder, "demo")
        self.assertIn("abc123", [r["id"] for r in json.loads(self.request("GET", "/api/repos")[2])])
        self.post("/api/repos/abc123/forget", {})
        self.assertNotIn("abc123", [r["id"] for r in json.loads(self.request("GET", "/api/repos")[2])])
        self.assertTrue(os.listdir(folder))
        self.post("/api/repos/abc123/forget", {}, expect=404)


class TokenBrowseTests(Browsing):
    token = TOKEN

    def test_reading_the_code_needs_the_token(self):
        self.env["CODEHUNTER_TOKEN"] = TOKEN
        self.publish()
        self.view("tree", expect=401)
        refused, _, _ = self.request("POST", "/api/hosted/Isai/demo/delete", b'{"confirm": "Isai/demo"}', {"Content-Type": "application/json"})
        self.assertEqual(refused, 401)
        status, _, _ = self.request("GET", "/api/hosted/Isai/demo/file?path=app.py", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)


class NoTokenTests(HostFixture):
    """Test local-only ports as they are published by docker compose."""

    def container_server(self, **settings):
        s = Settings(**{**self.settings.__dict__, **settings})
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(server.Api(s), "0.0.0.0"))
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]
        self.url = f"http://localhost:{self.port}"

    def test_the_network_address_is_accepted_only_with_a_token_or_the_local_only_setting(self):
        with mock.patch.object(server, "ThreadingHTTPServer") as made:
            with self.assertRaises(SystemExit) as refused:
                server.create_server("0.0.0.0", 0, Settings(**self.settings.__dict__))
            self.assertIn("CODEHUNTER_LOCAL_ONLY", str(refused.exception))
            server.create_server("0.0.0.0", 0, Settings(**{**self.settings.__dict__, "local_only": True}))
            made.assert_called_once()

    def test_the_setting_is_read_from_the_environment(self):
        with mock.patch.dict(os.environ, {"CODEHUNTER_LOCAL_ONLY": "1"}):
            self.assertTrue(Settings.from_env().local_only)
        with mock.patch.dict(os.environ, {"CODEHUNTER_LOCAL_ONLY": ""}):
            self.assertFalse(Settings.from_env().local_only)

    def test_push_and_browse_without_a_token_but_only_under_this_computers_name(self):
        self.container_server(local_only=True)
        demo = self.project()
        self.pg("remote", "add", "origin", f"{self.url}/Isai/demo", cwd=demo)
        self.pg("push", "-u", "origin", "main", cwd=demo)
        status, _, _ = self.request("GET", "/api/hosted/Isai/demo/tree")
        self.assertEqual(status, 200)
        for path in ("/api/hosted", "/api/hosted/Isai/demo/tree", "/Isai/demo/info/refs?service=git-upload-pack"):
            status, _, _ = self.request("GET", path, headers={"Host": "evil.example"})
            self.assertEqual(status, 403, path)

    def test_a_token_still_counts_when_one_is_set(self):
        self.container_server(local_only=True, api_token=TOKEN)
        status, _, _ = self.request("GET", "/api/hosted")
        self.assertEqual(status, 401)

    def test_a_page_on_another_site_cannot_create_or_read_a_repository(self):
        for site in ("cross-site", "same-site"):
            status, _, _ = self.request("GET", "/Isai/demo/info/refs?service=git-receive-pack", headers={"Sec-Fetch-Site": site})
            self.assertEqual(status, 403)
            status, _, _ = self.request("POST", "/Isai/demo/git-receive-pack", body=b"0000", headers={"Sec-Fetch-Site": site})
            self.assertEqual(status, 403)
        self.assertFalse(os.path.exists(self.server_repo()))

    def test_the_webhook_may_arrive_under_a_public_name(self):
        self.container_server(local_only=True, webhook_secret="hook")
        status, _, body = self.request("POST", "/webhook/github", body=b"{}", headers={"Host": "my-tunnel.example"})
        self.assertEqual(status, 401, body)                                  # reached the signature check


if __name__ == "__main__":
    unittest.main()
