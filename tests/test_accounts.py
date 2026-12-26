import argparse
import base64
import http.client
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from helpers import ROOT, GitTestCase, pgvector_problem
from test_hosting import HostFixture

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter import accounts, hosting, signin                               # noqa: E402
from codehunter.errors import GitError                                        # noqa: E402
from codehunter.repo import Repository                                        # noqa: E402

try:
    import psycopg                                                             # noqa: F401
    import pixeltable_pgserver
    HAVE_PG = True
except ImportError:
    HAVE_PG = False

PASSWORD = "correct horse"
CAN_REVIEW = importlib.util.find_spec("langgraph") is not None


class Unit(GitTestCase):
    def setUp(self):
        super().setUp()
        self.db = "sqlite:///" + os.path.join(self.tmp, "a.db").replace(os.sep, "/")
        self.a = accounts.Accounts(self.db)
        self.addCleanup(self.a.close)

    def refused(self, status, call, *args):
        with self.assertRaises(accounts.AccountError) as seen:
            call(*args)
        self.assertEqual(seen.exception.status, status, str(seen.exception))

    def test_the_first_account_is_the_admin_and_a_name_is_taken_once_in_any_capitals(self):
        self.assertTrue(self.a.register("Isai", PASSWORD)["admin"])
        self.assertFalse(self.a.register("meera", PASSWORD)["admin"])
        self.refused(409, self.a.register, "ISAI", PASSWORD)
        self.assertEqual(self.a.user("isai")["name"], "Isai")

    def test_names_and_passwords_that_will_not_do(self):
        for name in ("", "..", "a/b", "a b", "-x", "x" * 40):
            self.refused(400, self.a.register, name, PASSWORD)
        self.refused(400, self.a.register, "Isai", "short")
        self.refused(400, self.a.register, "Isai", "x" * 201)
        self.assertEqual(self.a.count(), 0)

    def test_passwords_and_tokens_are_not_stored_as_they_are(self):
        user = self.a.register("Isai", PASSWORD)
        _, secret = self.a.create_token(user, "laptop")
        session = self.a.start_session(user)
        with open(self.db[len("sqlite:///"):], "rb") as f:
            stored = f.read()
        for text in (PASSWORD, secret, session):
            self.assertNotIn(text.encode(), stored)

    def test_wrong_passwords_are_slowed_down_for_that_caller_and_name_only(self):
        self.a.register("Isai", PASSWORD)
        for _ in range(accounts.FAILURES_ALLOWED):
            self.refused(401, self.a.verify, "Isai", "not it at all", "10.0.0.1")
        self.refused(429, self.a.verify, "isai", PASSWORD, "10.0.0.1")
        self.assertEqual(self.a.verify("Isai", PASSWORD, "10.0.0.2")["name"], "Isai")
        self.refused(401, self.a.verify, "nobody", PASSWORD, "10.0.0.1")

    def test_the_invite_code_is_needed_and_cannot_be_guessed_without_end(self):
        invited = accounts.Accounts(self.db, "open sesame")
        self.addCleanup(invited.close)
        for code in ["", "wrong"] * (accounts.FAILURES_ALLOWED // 2):
            self.refused(403, invited.register, "Isai", PASSWORD, code, "10.0.0.1")
        self.refused(429, invited.register, "Isai", PASSWORD, "open sesame", "10.0.0.1")
        self.assertEqual(invited.register("Isai", PASSWORD, "open sesame", "10.0.0.2")["name"], "Isai")

    def test_a_new_password_signs_every_browser_out(self):
        user = self.a.register("Isai", PASSWORD)
        session = self.a.start_session(user)
        self.refused(401, self.a.change_password, user, "not it at all", "another password")
        self.a.change_password(user, PASSWORD, "another password")
        self.assertIsNone(self.a.session_user(session))
        self.refused(401, self.a.verify, "Isai", PASSWORD)

    def test_an_old_session_and_a_deleted_token_stop_working(self):
        user = self.a.register("Isai", PASSWORD)
        session = self.a.start_session(user)
        ident, secret = self.a.create_token(user, "  my   laptop ")
        self.assertEqual(self.a.token_user(secret)["name"], "Isai")
        self.assertEqual([t["label"] for t in self.a.tokens(user)], ["my laptop"])
        other = self.a.register("meera", PASSWORD)
        self.a.delete_token(other, ident)                    # not hers: nothing happens
        self.assertIsNotNone(self.a.token_user(secret))
        self.a.delete_token(user, ident)
        self.assertIsNone(self.a.token_user(secret))
        with mock.patch("time.time", return_value=time.time() + accounts.SESSION_SECONDS + 1):
            self.assertIsNone(self.a.session_user(session))


@unittest.skipUnless(HAVE_PG, "needs psycopg and pixeltable_pgserver (pip install 'psycopg[binary]' pixeltable-pgserver)")
class PostgresUnit(Unit):

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp(prefix="pgdata-")
        cls.addClassCleanup(shutil.rmtree, cls.folder, ignore_errors=True)
        cls.server = pixeltable_pgserver.get_server(cls.folder, cleanup_mode="stop")
        cls.addClassCleanup(cls.server.cleanup)
        problem = pgvector_problem(cls.server.get_uri())
        if problem:
            raise unittest.SkipTest(problem)

    def setUp(self):
        GitTestCase.setUp(self)
        self.db = self.server.get_uri()
        with psycopg.connect(self.db, autocommit=True) as c:
            c.execute("DROP TABLE IF EXISTS users, sessions, tokens, repo_access")
        self.a = accounts.Accounts(self.db)
        self.addCleanup(self.a.close)

    def test_passwords_and_tokens_are_not_stored_as_they_are(self):
        user = self.a.register("Isai", PASSWORD)
        _, secret = self.a.create_token(user, "laptop")
        session = self.a.start_session(user)
        stored = repr([self.a.db.all(f"SELECT * FROM {t}") for t in ("users", "sessions", "tokens")])
        for text in (PASSWORD, secret, session):
            self.assertNotIn(text, stored)

    def test_who_can_see_a_repository(self):
        user = self.a.register("Isai", PASSWORD)
        self.assertFalse(self.a.can_read(None, "Isai", "demo"))
        self.a.set_visibility("Isai", "demo", "public")
        self.a.set_visibility("isai", "demo.git", "public")             # twice: the row is replaced, not added
        self.assertTrue(self.a.can_read(None, "ISAI", "demo"))
        self.a.forget_access("Isai", "demo")
        self.assertTrue(self.a.can_read(user, "Isai", "demo"))
        self.assertFalse(self.a.can_read(None, "Isai", "demo"))


class Served(HostFixture):
    extra = {"accounts": True}

    def setUp(self):
        super().setUp()
        self.env.pop("CODEHUNTER_TOKEN", None)
        self.env["CODEHUNTER_HOME"] = os.path.join(self.tmp, "client")

    def api(self, method, path, body=None, cookie="", token="", headers=None, host=None):
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
        if cookie:
            hdrs["Cookie"] = cookie
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        status, got, data = self.request(method, path, None if body is None else json.dumps(body), hdrs, host)
        return status, got, json.loads(data) if data[:1] in (b"{", b"[") else data

    def signup(self, name="Isai"):
        status, headers, answer = self.api("POST", "/api/signup", {"username": name, "password": PASSWORD})
        self.assertEqual(status, 201, answer)
        return headers["Set-Cookie"].split(";")[0]

    def token_for(self, name):
        status, _, answer = self.api("POST", "/api/tokens/login", {"username": name, "password": PASSWORD})
        self.assertEqual(status, 201, answer)
        return answer["token"]

    def address(self, owner, repo, secret=""):
        who = f"{owner}:{secret}@" if secret else ""
        return f"http://{who}localhost:{self.port}/{owner}/{repo}"

    def two_people(self):
        cookies = {name: self.signup(name) for name in ("Isai", "meera")}
        tokens = {name: self.token_for(name) for name in ("Isai", "meera")}
        work = self.project()
        self.env["CODEHUNTER_TOKEN"] = tokens["Isai"]
        self.pg("remote", "add", "origin", self.address("Isai", "demo"), cwd=work)
        self.pg("push", "origin", "main", cwd=work)
        self.env.pop("CODEHUNTER_TOKEN")
        return cookies, tokens, work


class PermissionTests(Served):
    def test_without_signing_in_nothing_can_be_pushed_or_read(self):
        work = self.project()
        self.pg("remote", "add", "origin", self.address("Isai", "demo"), cwd=work)
        refused = self.pg("push", "origin", "main", cwd=work, check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(f"hunt login http://localhost:{self.port}", refused.stderr.decode())
        self.assertFalse(os.path.exists(self.server_repo()))

    def test_a_private_repository_is_invisible_to_everyone_else(self):
        cookies, tokens, work = self.two_people()
        self.judge_fsck()
        for cookie in ("", cookies["meera"]):
            status, _, listed = self.api("GET", "/api/hosted", cookie=cookie)
            self.assertEqual((status, listed["repos"], listed["pushes"]), (200, [], []))
            self.assertEqual(self.api("GET", "/api/repos", cookie=cookie)[2], [])
            self.assertEqual(self.api("GET", "/api/hosted/Isai/demo/browse", cookie=cookie)[0], 404)
        status, _, listed = self.api("GET", "/api/hosted", cookie=cookies["Isai"])
        self.assertEqual([(r["full_name"], r["visibility"], r["mine"]) for r in listed["repos"]], [("Isai/demo", "private", True)])

        refs = "/Isai/demo/info/refs?service=git-upload-pack"
        self.assertEqual(self.request("GET", refs)[0], 401)
        basic = "Basic " + base64.b64encode(f"meera:{tokens['meera']}".encode()).decode()
        self.assertEqual(self.request("GET", refs, headers={"Authorization": basic})[0], 404)
        self.assertEqual(self.request("GET", "/Isai/nothing/info/refs?service=git-upload-pack")[0], 401)   # Conceal whether the repository exists.
        # pushing into someone else's name, existing or not
        self.env["CODEHUNTER_TOKEN"] = tokens["meera"]
        for repo in ("demo", "new-one"):
            self.pg("remote", "add", repo, self.address("Isai", repo), cwd=work)
            self.assertNotEqual(self.pg("push", repo, "main", cwd=work, check=False).returncode, 0)
        self.assertFalse(os.path.exists(self.server_repo(name="new-one")))
        for action, body in (("delete", {"confirm": "Isai/demo"}), ("visibility", {"visibility": "public"})):
            self.assertEqual(self.api("POST", f"/api/hosted/Isai/demo/{action}", body, cookie=cookies["meera"])[0], 404, action)
        repo_id = self.api("GET", "/api/repos", cookie=cookies["Isai"])[2]
        if repo_id:                                           # there once the push has been reviewed
            for action in ("review", "forget"):
                self.assertEqual(self.api("POST", f"/api/repos/{repo_id[0]['id']}/{action}", {}, cookie=cookies["meera"])[0], 404)
        self.assertTrue(os.path.exists(self.server_repo()))

    def test_a_public_repository_can_be_read_by_all_and_changed_by_its_owner_only(self):
        cookies, tokens, work = self.two_people()
        status, _, answer = self.api("POST", "/api/hosted/Isai/demo/visibility", {"visibility": "public"}, cookie=cookies["Isai"])
        self.assertEqual(status, 200, answer)
        copy = os.path.join(self.tmp, "copy")
        self.pg("clone", self.address("Isai", "demo"), copy, cwd=self.tmp)
        self.assertEqual(self.slurp(os.path.join(copy, "a.py")), "import os\nprint('hi')\n")
        self.assertEqual([r["mine"] for r in self.api("GET", "/api/hosted")[2]["repos"]], [False])
        self.write("c.txt", "mine now\n", cwd=copy)
        self.pg("add", ".", cwd=copy)
        self.tick()
        self.pg("commit", "-qm", "second", cwd=copy)
        self.assertNotEqual(self.pg("push", "origin", "main", cwd=copy, check=False).returncode, 0)     # nobody
        self.env["CODEHUNTER_TOKEN"] = tokens["meera"]
        refused = self.pg("push", "origin", "main", cwd=copy, check=False)
        self.assertIn("only push to your own repositories", refused.stderr.decode())
        self.assertEqual(self.api("POST", "/api/hosted/Isai/demo/delete", {"confirm": "Isai/demo"}, cookie=cookies["meera"])[0], 403)
        self.assertEqual(self.api("POST", "/api/hosted/Isai/demo/delete", {"confirm": "Isai/demo"})[0], 401)

    def test_a_new_repository_is_made_under_your_own_name_whatever_you_ask(self):
        cookie = self.signup("meera")
        status, _, made = self.api("POST", "/api/hosted", {"owner": "Isai", "name": "notes", "visibility": "public"}, cookie=cookie)
        self.assertEqual(status, 201, made)
        self.assertEqual((made["full_name"], made["visibility"]), ("meera/notes", "public"))
        self.assertEqual(self.api("POST", "/api/hosted", {"name": "notes"}, cookie=cookie)[0], 400)
        self.assertEqual(self.api("POST", "/api/hosted", {"name": "../x"}, cookie=cookie)[0], 400)
        self.assertEqual(self.api("POST", "/api/hosted", {"name": "x", "visibility": "secret"}, cookie=cookie)[0], 400)
        self.assertEqual(self.api("POST", "/api/hosted", {"name": "y"})[0], 401)
        self.assertEqual(self.api("POST", "/api/hosted/meera/notes/delete", {"confirm": "meera/notes"}, cookie=cookie)[0], 200)

    def test_deleting_a_repository_also_forgets_that_it_was_public(self):
        cookie = self.signup()
        self.api("POST", "/api/hosted", {"name": "notes", "visibility": "public"}, cookie=cookie)
        self.api("POST", "/api/hosted/Isai/notes/delete", {"confirm": "Isai/notes"}, cookie=cookie)
        self.api("POST", "/api/hosted", {"name": "notes"}, cookie=cookie)
        self.assertEqual(self.api("GET", "/api/hosted")[2]["repos"], [])

    def test_real_git_works_with_your_password_or_the_token_hunt_saved(self):
        self.signup()
        secret = self.token_for("Isai")
        work = self.real_repo("real")
        self.write("a.txt", "one\n", cwd=work)
        self.git("add", ".", cwd=work)
        self.git("commit", "-qm", "one", cwd=work)
        self.git("push", self.address("Isai", "from-git", secret), "main", cwd=work)
        self.judge_fsck(name="from-git")
        self.git("clone", "-q", self.address("Isai", "from-git", secret), os.path.join(self.tmp, "back"), cwd=self.tmp)
        typed = self.address("Isai", "from-git", PASSWORD.replace(" ", "%20"))
        self.git("clone", "-q", typed, os.path.join(self.tmp, "back2"), cwd=self.tmp)


class WebTests(Served):
    def test_the_session_cookie(self):
        _, headers, _ = self.api("POST", "/api/signup", {"username": "Isai", "password": PASSWORD})
        for part in ("HttpOnly", "SameSite=Lax", "Path=/"):
            self.assertIn(part, headers["Set-Cookie"])
        self.assertNotIn("Secure", headers["Set-Cookie"])
        _, headers, _ = self.api("POST", "/api/login", {"username": "Isai", "password": PASSWORD},
                                 headers={"X-Forwarded-Proto": "https"})
        self.assertIn("Secure", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertEqual(self.api("GET", "/api/config", cookie=cookie)[2]["user"]["name"], "Isai")
        _, headers, _ = self.api("POST", "/api/logout", {}, cookie=cookie)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertIsNone(self.api("GET", "/api/config", cookie=cookie)[2]["user"])

    def test_another_site_cannot_act_for_you(self):
        cookie = self.signup()
        status, _, _ = self.api("POST", "/api/hosted", {"name": "x"}, cookie=cookie, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        status, _, _ = self.api("POST", "/api/hosted", {"name": "x"}, cookie=cookie,
                                headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)

    def test_a_token_cannot_change_the_account(self):
        cookie = self.signup()
        secret = self.token_for("Isai")
        ident = self.api("GET", "/api/tokens", cookie=cookie)[2][0]["id"]
        for path, body in ((f"/api/tokens/{ident}/delete", {}), ("/api/password", {"old": PASSWORD, "new": "another one"})):
            self.assertEqual(self.api("POST", path, body, token=secret)[0], 403, path)
        self.assertEqual(self.api("GET", "/api/tokens", token=secret)[0], 403)
        listed = self.api("GET", "/api/tokens", cookie=cookie)[2]
        self.assertNotIn(secret, json.dumps(listed))
        self.assertEqual(self.api("POST", f"/api/tokens/{ident}/delete", {}, cookie=cookie)[0], 200)
        self.assertEqual(self.api("GET", "/api/config", token=secret)[0], 401)      # that computer is signed out

    def test_without_an_invite_code_only_this_computer_can_make_accounts(self):
        body = {"username": "stranger", "password": PASSWORD}
        for headers, host in (({"X-Forwarded-For": "203.0.113.9"}, None), ({"Cf-Connecting-Ip": "203.0.113.9"}, None),
                              ({}, "some-words.trycloudflare.com")):
            status, _, answer = self.api("POST", "/api/signup", body, headers=headers, host=host)
            self.assertEqual(status, 403, answer)
            self.assertIn("CODEHUNTER_SIGNUP_CODE", answer["error"])
        self.signup()
        # signing in from outside is fine
        status, _, _ = self.api("POST", "/api/login", {"username": "Isai", "password": PASSWORD},
                                headers={"X-Forwarded-For": "203.0.113.9"}, host="some-words.trycloudflare.com")
        self.assertEqual(status, 200)

    def chunked(self, path, raw):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        conn.putrequest("POST", path, skip_host=True)
        conn.putheader("Host", f"localhost:{self.port}")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        conn.send(raw)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_a_body_sent_in_chunks_as_tunnels_do(self):
        body = json.dumps({"username": "Isai", "password": PASSWORD}).encode()
        status, data = self.chunked("/api/signup", b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))
        self.assertEqual(status, 201, data)
        for raw in (b"7fffffff\r\n", b"-1\r\n", b"not a size\r\n"):
            self.assertEqual(self.chunked("/api/login", raw)[0], 413, raw)

    def test_many_wrong_passwords(self):
        self.signup()
        codes = [self.api("POST", "/api/login", {"username": "Isai", "password": "not it at all"})[0]
                 for _ in range(accounts.FAILURES_ALLOWED + 1)]
        self.assertEqual(codes[-2:], [401, 429])


@unittest.skipUnless(CAN_REVIEW, "the review needs langgraph (pip install .[ai])")
class AutoReviewTests(Served):
    extra = {"accounts": True, "auto_review": True}

    def test_a_push_is_reviewed_by_itself_and_only_its_readers_see_it(self):
        cookies, _, _ = self.two_people()
        self.httpd.api.wait_for_reviews()
        repos = self.api("GET", "/api/repos", cookie=cookies["Isai"])[2]
        self.assertEqual([(r["name"], r["can_write"]) for r in repos], [("Isai/demo", True)])
        self.assertNotIn("path", repos[0])
        for _ in range(200):
            runs = self.api("GET", f"/api/repos/{repos[0]['id']}/runs", cookie=cookies["Isai"])[2]
            if runs and runs[0]["status"] == "done":
                break
            time.sleep(0.1)
        self.assertEqual(runs[0]["status"], "done")
        run = f"/api/runs/{runs[0]['id']}"
        self.assertEqual(self.api("GET", run, cookie=cookies["Isai"])[0], 200)
        for cookie in ("", cookies["meera"]):
            self.assertEqual(self.api("GET", run, cookie=cookie)[0], 404)
            self.assertEqual(self.api("GET", f"/api/repos/{repos[0]['id']}/runs", cookie=cookie)[0], 404)


class AttackTests(Served):

    def test_a_revision_cannot_name_a_file_of_the_server(self):
        cookies, _, _ = self.two_people()
        secret = os.path.join(self.tmp, "secret.txt")
        with open(secret, "w") as f:
            f.write("TOP-SECRET-LINE\n")
        repo = Repository(self.server_repo())
        climb = os.path.relpath(secret, repo.git_dir).replace(os.sep, "/")
        for rev in (secret, climb, "refs/" + climb, climb + "@{0}", secret + "~1", "config", "../../../" + climb):
            self.assertIsNone(repo.read_ref(rev), rev)
            try:
                repo.resolve(rev)
                self.fail(f"{rev!r} was accepted")
            except GitError as exc:
                self.assertNotIn("TOP-SECRET", str(exc))
        with self.assertRaises(GitError):
            repo.update_ref(climb, "0" * 40)
        self.assertEqual(self.slurp(secret), "TOP-SECRET-LINE\n")
        if CAN_REVIEW:
            self.httpd.api.settings.auto_review = False
            listed = self.api("GET", "/api/repos", cookie=cookies["Isai"])[2]
            for record in listed:
                status, _, answer = self.api("POST", f"/api/repos/{record['id']}/review", {"rev": climb}, cookie=cookies["Isai"])
                self.assertNotIn("TOP-SECRET", json.dumps(answer))

    def forged(self, address):
        return self.api("POST", "/api/login", {"username": "Isai", "password": "not it at all"},
                        headers={"X-Forwarded-For": address})[0]

    def test_a_made_up_visitor_address_does_not_give_more_tries(self):
        self.signup()
        codes = [self.forged(f"198.51.100.{i}") for i in range(accounts.FAILURES_ALLOWED + 1)]
        self.assertEqual(codes[-1], 429)

    def test_behind_a_known_proxy_each_visitor_is_counted_alone(self):
        self.signup()
        self.httpd.api.settings.trust_proxy = True
        for _ in range(accounts.FAILURES_ALLOWED):
            self.forged("made.up, 198.51.100.1")
        self.assertEqual(self.forged("other.made.up, 198.51.100.1"), 429)      # the last entry is the proxy's
        self.assertEqual(self.forged("198.51.100.2"), 401)

    def test_tries_at_the_same_moment_are_counted_too(self):
        self.signup()
        codes = []
        threads = [threading.Thread(target=lambda: codes.append(self.forged(""))) for _ in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(codes.count(401), accounts.FAILURES_ALLOWED)

    def test_a_repository_removed_outside_the_web_page_comes_back_private(self):
        cookie = self.signup()
        self.api("POST", "/api/hosted", {"name": "notes", "visibility": "public"}, cookie=cookie)
        hosting.HostedRepos(self.hosted_dir).delete("Isai", "notes")
        work = self.project()
        self.env["CODEHUNTER_TOKEN"] = self.token_for("Isai")
        self.pg("remote", "add", "origin", self.address("Isai", "notes"), cwd=work)
        self.pg("push", "origin", "main", cwd=work)
        self.assertEqual(self.api("GET", "/api/hosted")[2]["repos"], [])


class LoginCommandTests(Served):
    def login(self, username="Isai", password=PASSWORD):
        args = argparse.Namespace(url=self.url, username=username)
        with mock.patch.dict(os.environ, {"CODEHUNTER_HOME": self.env["CODEHUNTER_HOME"]}), \
                mock.patch("getpass.getpass", return_value=password), mock.patch("sys.stdout"):
            return signin.cmd_login(args)

    def test_log_in_once_then_push_and_log_out(self):
        self.signup()
        work = self.project()
        self.pg("remote", "add", "origin", self.address("Isai", "demo"), cwd=work)
        self.assertEqual(self.login(), 0)
        saved = os.path.join(self.env["CODEHUNTER_HOME"], "credentials.json")
        self.assertNotIn(PASSWORD, self.slurp(saved))
        if os.name != "nt":
            self.assertEqual(os.stat(saved).st_mode & 0o777, 0o600)
        self.pg("push", "origin", "main", cwd=work)
        self.pg("clone", self.address("Isai", "demo"), os.path.join(self.tmp, "copy"), cwd=self.tmp)
        with open(saved, encoding="utf-8") as f:
            secret = next(iter(json.load(f).values()))["token"]
        self.assertIn("Signed out", self.pg_out("logout", self.url, cwd=work))
        self.assertEqual(self.api("GET", "/api/config", token=secret)[0], 401)       # gone on the server too
        refused = self.pg("fetch", "origin", cwd=work, check=False)
        self.assertIn("hunt login", refused.stderr.decode())

    def test_a_wrong_password_saves_nothing(self):
        self.signup()
        with self.assertRaisesRegex(Exception, "wrong user name or password"):
            self.login(password="not it at all")
        self.assertFalse(os.path.exists(os.path.join(self.env["CODEHUNTER_HOME"], "credentials.json")))

    def test_the_token_goes_to_no_other_server(self):
        with mock.patch.dict(os.environ, {"CODEHUNTER_HOME": self.env["CODEHUNTER_HOME"]}):
            signin.save("http://localhost:8765", "Isai", "hunt_secret")
            self.assertEqual(signin.lookup("http://localhost:8765/Isai/demo"), ("Isai", "hunt_secret"))
            for other in ("http://localhost:8766/x/y", "https://localhost:8765/x/y", "http://localhost.evil.example:8765/x/y",
                          "http://github.com/x/y"):
                self.assertIsNone(signin.lookup(other), other)


class NoAccountsStillTheSame(HostFixture):
    def test_without_accounts_there_is_nothing_to_sign_in_to(self):
        status, _, data = self.request("GET", "/api/config")
        self.assertFalse(json.loads(data)["accounts"])
        refused = self.pg("login", self.url, cwd=self.tmp, check=False)
        self.assertIn("not a hunt server with accounts", refused.stderr.decode())


if __name__ == "__main__":
    unittest.main()
