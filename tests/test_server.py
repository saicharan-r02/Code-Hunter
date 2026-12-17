"""The HTTP server: API, dashboard files, security rules, and the GitHub webhook end to end."""

import http.client
import json
import os
import sys
import threading
import time
import unittest

from gitserver import GitHTTPServer
from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter import pipeline, server, triggers                          # noqa: E402
from codehunter.repo import repo_dirname                                      # noqa: E402
from codehunter.settings import Settings                                     # noqa: E402

A = ("import os\n\n\ndef total(rows, tax):\n    unused_total = 0\n    subtotal = 0\n    for row in rows:\n        subtotal += row.price * row.qty\n"
     "    if subtotal > 100:\n        subtotal -= 10\n    return subtotal * (1 + tax)\n")
B = ("def cost(items, vat):\n    amount = 0\n    for item in items:\n        amount += item.price * item.qty\n    if amount > 100:\n"
     "        amount -= 10\n    return amount * (1 + vat)\n\n\nprint(cost([], 0.2))\n")
SECRET = "s3cret-for-tests"


class ServerBase(GitTestCase):
    token = ""
    secret = SECRET

    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.write("a.py", A)
        self.write("b.py", B)
        self.pg("add", ".")
        self.pg("commit", "-qm", "init")
        self.settings = Settings(home=os.path.join(self.tmp, "ch"), database_url="sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"),
                                 llm="offline", embeddings="hash", api_token=self.token, webhook_secret=self.secret,
                                 redis_url="redis://127.0.0.1:9/0")
        self.addCleanup(pipeline.forget_runtimes)
        server.DELIVERIES.clear()
        self.httpd = server.create_server("127.0.0.1", 0, self.settings)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.httpd.server_close)

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = {"Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def get_json(self, path, **kw):
        status, _, data = self.request("GET", path, **kw)
        return status, json.loads(data or b"{}")

    def post_json(self, path, payload, headers=None):
        return self.request("POST", path, body=json.dumps(payload).encode(), headers={"Content-Type": "application/json", **(headers or {})})

    def review_here(self):
        info = pipeline.start_review(self.work, settings=self.settings, executor="inline")
        pipeline.wait_for_run(info["run"], self.settings, timeout=60)
        return info


class Api(ServerBase):
    def test_health_and_config(self):
        self.assertEqual(self.get_json("/api/health"), (200, {"ok": True}))
        status, cfg = self.get_json("/api/config")
        self.assertEqual((status, cfg["database"], cfg["reviewer"], cfg["webhook"]), (200, "sqlite", "offline", True))

    def test_repositories_runs_report_and_source(self):
        info = self.review_here()
        status, repos = self.get_json("/api/repos")
        self.assertEqual((status, len(repos), repos[0]["id"]), (200, 1, info["repo"]))
        self.assertEqual(repos[0]["latest"]["id"], info["run"])
        status, runs = self.get_json(f"/api/repos/{info['repo']}/runs")
        self.assertEqual([r["id"] for r in runs], [info["run"]])
        status, rep = self.get_json(f"/api/runs/{info['run']}")
        self.assertEqual(status, 200)
        self.assertEqual({f["path"] for f in rep["files"]}, {"a.py", "b.py"})
        self.assertEqual(len(rep["duplicates"]), 1)
        self.assertTrue(rep["duplicates"][0]["suggestion"]["verified"])
        status, src = self.get_json(f"/api/runs/{info['run']}/source?path=a.py")
        self.assertEqual((status, src["text"]), (200, A))

    def test_source_only_for_files_the_run_reviewed(self):
        info = self.review_here()
        for path in ("../../../etc/passwd", "/etc/passwd", "nope.py", "README", ".git/config", ".hunt/config"):
            status, _ = self.get_json(f"/api/runs/{info['run']}/source?path={path}")
            self.assertEqual(status, 404, path)

    def test_unknown_run_and_endpoint(self):
        self.assertEqual(self.get_json("/api/runs/abc123")[0], 404)
        self.assertEqual(self.get_json("/api/nothing")[0], 404)

    def test_review_button_twice_without_a_new_commit_adds_no_run(self):
        info = self.review_here()
        before = len(self.get_json(f"/api/repos/{info['repo']}/runs")[1])
        for _ in range(3):                                     # clicking again and again
            status, _, data = self.post_json(f"/api/repos/{info['repo']}/review", {"rev": "HEAD", "executor": "inline"})
            answer = json.loads(data)
            self.assertEqual((status, answer["run"], answer["unchanged"]), (202, info["run"], True))
        self.assertEqual(len(self.get_json(f"/api/repos/{info['repo']}/runs")[1]), before)
        # "Review again anyway" sends force and does start a new run
        status, _, data = self.post_json(f"/api/repos/{info['repo']}/review", {"rev": "HEAD", "force": True, "executor": "inline"})
        forced = json.loads(data)
        self.assertNotEqual(forced["run"], info["run"])
        self.assertFalse(forced.get("unchanged", False))
        pipeline.wait_for_run(forced["run"], self.settings, timeout=60)

    def test_review_button_starts_a_run(self):
        info = self.review_here()
        status, _, data = self.post_json(f"/api/repos/{info['repo']}/review", {"rev": "HEAD", "force": True, "executor": "inline"})
        self.assertEqual(status, 202)
        started = json.loads(data)
        row = pipeline.wait_for_run(started["run"], self.settings, timeout=60)
        self.assertEqual((row["status"], started["queued"]), ("done", 2))
        self.assertEqual(self.post_json("/api/repos/nope/review", {})[0], 404)

    def test_writes_need_json_content_type(self):
        info = self.review_here()
        status, _, _ = self.request("POST", f"/api/repos/{info['repo']}/review", body=b"{}", headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _, _ = self.request("POST", f"/api/repos/{info['repo']}/review", body=b"not json", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)

    def test_dashboard_files_are_served_with_safe_headers(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<div id=\"root\">", body)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        asset = next(n for n in os.listdir(os.path.join(server.WEB_DIST, "assets")) if n.endswith(".js"))
        status, headers, _ = self.request("GET", f"/assets/{asset}")
        self.assertEqual((status, headers["Content-Type"].split(";")[0]), (200, "text/javascript"))

    def test_unknown_paths_show_the_app_and_never_leave_the_dashboard_folder(self):
        for path in ("/some/page", "/../../codehunter/main.py", "/..%2f..%2fcodehunter%2fmain.py", "/assets/../../../../etc/passwd"):
            status, _, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(b"<div id=\"root\">", body, path)
            self.assertNotIn(b"def main", body)

    def test_other_websites_cannot_talk_to_a_local_server_through_dns_tricks(self):
        self.assertEqual(self.request("GET", "/api/repos", host="evil.example")[0], 403)
        self.assertEqual(self.request("GET", "/api/repos", host="evil.example:8765")[0], 403)
        self.assertEqual(self.request("GET", "/api/repos", host="localhost:1234")[0], 200)
        self.assertEqual(self.request("GET", "/api/repos", host="[::1]:1234")[0], 200)


class Token(ServerBase):
    token = "long-random-token"

    def test_api_needs_the_token_but_health_and_static_files_do_not(self):
        self.assertEqual(self.request("GET", "/api/repos")[0], 401)
        self.assertEqual(self.request("GET", "/api/repos", headers={"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self.request("GET", "/api/repos", headers={"Authorization": "Bearer long-random-token"})[0], 200)
        self.assertEqual(self.request("GET", "/api/health")[0], 200)
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.post_json("/api/repos/x/review", {})[0], 401)

    def test_refuses_to_listen_on_the_network_without_a_token(self):
        with self.assertRaises(SystemExit) as ctx:
            server.create_server("0.0.0.0", 0, Settings(api_token=""))
        self.assertIn("CODEHUNTER_API_TOKEN", str(ctx.exception))
        ok = server.create_server("0.0.0.0", 0, Settings(api_token="x"))
        ok.server_close()


class Webhook(ServerBase):
    def signed(self, payload, secret=SECRET, event="push"):
        body = json.dumps(payload).encode()
        return self.request("POST", "/webhook/github", body=body,
                            headers={"Content-Type": "application/json", "X-GitHub-Event": event,
                                     "X-Hub-Signature-256": triggers.sign(secret, body)})

    def test_bad_or_missing_signature_is_rejected_before_anything_else(self):
        body = json.dumps({"zen": "x"}).encode()
        self.assertEqual(self.request("POST", "/webhook/github", body=body, headers={"X-GitHub-Event": "ping"})[0], 401)
        self.assertEqual(self.signed({"zen": "x"}, secret="wrong")[0], 401)
        self.assertEqual(self.request("POST", "/webhook/github", body=body,
                                      headers={"X-Hub-Signature-256": "sha256=" + "0" * 64, "X-GitHub-Event": "ping"})[0], 401)
        self.assertEqual(server.DELIVERIES.__len__(), 0)

    def test_signature_check_is_the_documented_hmac(self):
        body = b'{"a":1}'
        import hashlib
        import hmac
        expected = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        self.assertTrue(triggers.verify_signature(SECRET, body, expected))
        self.assertFalse(triggers.verify_signature(SECRET, body + b" ", expected))
        self.assertFalse(triggers.verify_signature("", body, expected))
        self.assertFalse(triggers.verify_signature(SECRET, body, None))
        self.assertFalse(triggers.verify_signature(SECRET, body, expected.replace("sha256=", "sha1=")))

    def test_ping_and_other_events(self):
        status, _, data = self.signed({"zen": "Keep it logically awesome."}, event="ping")
        self.assertEqual((status, json.loads(data)["status"]), (200, "pong"))
        status, _, data = self.signed({}, event="issues")
        self.assertEqual((status, json.loads(data)["status"]), (202, "ignored"))

    def test_webhook_is_off_without_a_secret(self):
        self.httpd.RequestHandlerClass = server.make_handler(server.Api(Settings(**{**self.settings.__dict__, "webhook_secret": ""})), "127.0.0.1")
        self.assertEqual(self.request("POST", "/webhook/github", body=b"{}")[0], 503)

    def wait_delivery(self):
        deadline = time.time() + 60
        while time.time() < deadline:
            if server.DELIVERIES and server.DELIVERIES[0]["result"].get("status") != "working":
                return server.DELIVERIES[0]["result"]
            time.sleep(0.1)
        self.fail("the webhook never finished")

    def test_push_for_a_repository_nobody_registered_is_ignored_politely(self):
        status, _, data = self.signed({"ref": "refs/heads/main", "after": "a" * 40, "repository": {"full_name": "nobody/nothing"}})
        self.assertEqual((status, json.loads(data)["status"]), (202, "accepted"))
        self.assertEqual(self.wait_delivery()["status"], "ignored")


class WebhookEndToEnd(ServerBase):
    """A push to a real git server -> signed event -> codehunter fetches the new commit -> only the changed file is reviewed."""

    def setUp(self):
        super().setUp()
        self.src = self.real_repo("origin_work")
        self.work_src = self.src
        self.real_write("a.py", A)
        self.real_write("b.py", B)
        self.real_write("c.py", "def solo():\n    return 1\n\n\nprint(solo())\n")
        self.git("add", "-A", cwd=self.src)
        self.git("commit", "-q", "-m", "first", cwd=self.src)
        self.srv_root = self.new_dir("srv")
        self.bare = os.path.join(self.srv_root, "repo.git")
        self.git("clone", "-q", "--bare", self.src, self.bare, cwd=self.srv_root)
        self.http = GitHTTPServer(self.srv_root, self.env)
        self.http.__enter__()
        self.addCleanup(self.http.__exit__, None, None, None)
        self.clone = os.path.join(self.tmp, "clone")
        self.pg("clone", f"{self.http.url}/repo.git", self.clone, cwd=self.tmp)

    def real_write(self, rel, text):
        with open(os.path.join(self.src, rel), "w", newline="\n") as f:
            f.write(text)

    def push_event(self, after):
        return {"ref": "refs/heads/main", "after": after, "before": "0" * 40,
                "repository": {"full_name": "Me/Project", "default_branch": "main"}}

    def send(self, payload):
        body = json.dumps(payload).encode()
        return self.request("POST", "/webhook/github", body=body,
                            headers={"Content-Type": "application/json", "X-GitHub-Event": "push", "X-Hub-Signature-256": triggers.sign(SECRET, body)})

    def finish(self):
        deadline = time.time() + 90
        while time.time() < deadline:
            if server.DELIVERIES and server.DELIVERIES[0]["result"].get("status") != "working":
                return server.DELIVERIES[0]["result"]
            time.sleep(0.2)
        self.fail("the webhook never finished")

    def test_push_event_updates_the_local_copy_and_reviews_only_what_changed(self):
        store = pipeline.get_runtime(self.settings).store
        triggers.register_repo(store, self.clone, remote="me/project")
        first_sha = self.git_out("rev-parse", "HEAD", cwd=self.src).strip()
        self.send(self.push_event(first_sha))
        first = self.finish()
        self.assertEqual(first["status"], "queued", first)
        row = pipeline.wait_for_run(first["run"], self.settings, timeout=60)
        self.assertEqual((row["status"], row["total"], first["queued"]), ("done", 3, 3))
        self.assertEqual(row["commit_sha"], first_sha)

        # someone pushes a one-file change
        self.real_write("c.py", "def solo():\n    return 2\n\n\nprint(solo())\n")
        self.git("commit", "-q", "-am", "edit c", cwd=self.src)
        self.git("push", "-q", self.bare, "main", cwd=self.src)
        second_sha = self.git_out("rev-parse", "HEAD", cwd=self.src).strip()
        server.DELIVERIES.clear()
        self.send(self.push_event(second_sha))
        second = self.finish()
        self.assertEqual(second["status"], "queued", second)
        self.assertEqual((second["queued"], second["reused"]), (1, 2))
        row = pipeline.wait_for_run(second["run"], self.settings, timeout=60)
        self.assertEqual((row["status"], row["commit_sha"]), ("done", second_sha))
        # the commit really came over codehunter's own fetch
        self.assertEqual(self.git_out(f"--git-dir={os.path.join(self.clone, repo_dirname())}", "rev-parse", "origin/main").strip(), second_sha)

    def test_pushes_to_other_branches_and_deleted_branches_are_not_reviewed(self):
        store = pipeline.get_runtime(self.settings).store
        triggers.register_repo(store, self.clone, remote="me/project")
        other = {**self.push_event("b" * 40), "ref": "refs/heads/feature"}
        self.send(other)
        self.assertIn("only 'main' is reviewed", self.finish()["reason"])
        server.DELIVERIES.clear()
        gone = {**self.push_event("0" * 40), "deleted": True}
        self.send(gone)
        self.assertIn("deleted", self.finish()["reason"])

    def test_a_commit_that_cannot_be_fetched_is_reported_not_crashed_on(self):
        store = pipeline.get_runtime(self.settings).store
        triggers.register_repo(store, self.clone, remote="me/project")
        self.send(self.push_event("c" * 40))
        result = self.finish()
        self.assertEqual(result["status"], "error")
        self.assertIn("is not in", result["reason"])


if __name__ == "__main__":
    unittest.main()
