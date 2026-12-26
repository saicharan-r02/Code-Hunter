from __future__ import annotations

import base64
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import sys
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import browse, hosting, limits, pipeline, triggers
from .accounts import SESSION_SECONDS, AccountError, Accounts
from .errors import GitError
from .settings import Settings
from .report import run_report

WEB_DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "dist")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
MAX_BODY = 5 * 1024 * 1024
DELIVERIES: deque = deque(maxlen=50)
GIT_PATH = re.compile(r"/([^/]+)/([^/]+)/(info/refs|git-upload-pack|git-receive-pack)")
COOKIE = "hunt_session"
NOT_SIGNED_IN = "sign in first"


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


class Api:

    def __init__(self, settings: Settings):
        self.settings = settings
        self._workers = (0.0, [])
        self.accounts = Accounts(settings.db_url, settings.signup_code) if settings.accounts else None
        self.signups = limits.SignupRate()
        self._review_locks: dict[str, threading.Lock] = {}
        self._reviewing: list[threading.Thread] = []

    @property
    def rt(self):
        return pipeline.get_runtime(self.settings)

    def workers(self) -> list[str]:
        at, cached = self._workers
        if time.time() - at > 10:
            cached = pipeline.workers_online(timeout=0.8) if pipeline.broker_up(self.settings.redis_url, 0.5) else []
            self._workers = (time.time(), cached)
        return cached

    def hosted_name(self, record: dict) -> tuple[str, str] | None:
        try:
            parts = os.path.relpath(record["path"], self.hosted_repos.root).split(os.sep)
        except ValueError:                                           # Windows: another drive
            return None
        return (parts[0], parts[1]) if len(parts) == 2 and parts[0] != ".." else None

    def allowed(self, user: dict | None, record: dict, write: bool = False) -> bool:
        if self.accounts is None:
            return True
        hosted = self.hosted_name(record)
        if hosted is None:
            return bool(user and user["admin"])
        return self.accounts.can_write(user, hosted[0]) if write else self.accounts.can_read(user, *hosted)

    def record(self, repo_id: str) -> dict | None:
        return next((r for r in self.rt.store.repos() if r["id"] == repo_id), None)

    def run_record(self, run: str) -> dict | None:
        row = self.rt.store.get_run(run)
        return self.record(row["repo"]) if row else None

    def canonical(self, owner: str, name: str) -> tuple[str, str]:
        name = hosting.clean_repo_name(name)
        if self.accounts is None:
            return owner, name
        for have_owner, have_name in self.hosted_repos.names():
            if (have_owner.lower(), have_name.lower()) == (owner.lower(), name.lower()):
                return have_owner, have_name
        user = self.accounts.user(owner)
        return (user["name"] if user else owner), name

    def config(self, user: dict | None = None) -> dict:
        from . import __version__
        s = self.settings
        out = {"version": __version__, "accounts": self.accounts is not None, "auto_review": s.auto_review,
               "token_required": bool(s.api_token) and self.accounts is None, "webhook": bool(s.webhook_secret)}
        if self.accounts is not None:
            out["user"] = {"name": user["name"], "admin": user["admin"]} if user else None
            out["invite_needed"] = bool(s.signup_code)
        return {**out, "database": self.rt.store.kind, "embedder": self.rt.embedder.name,
                "reviewer": "model:" + s.chat_model if self.rt.llm is not None else "offline", "workers": self.workers()}

    def repos(self, user: dict | None = None) -> list[dict]:
        out = []
        for r in self.rt.store.repos():
            if not self.allowed(user, r):
                continue
            latest = self.rt.store.latest_run(r["id"])
            hosted = self.hosted_name(r)
            entry = {**r, "files": self.rt.store.counts(r["id"])["files"], "latest": latest,
                     "can_write": self.allowed(user, r, write=True)}
            if hosted:
                entry["name"] = "/".join(hosted)
                if self.accounts is not None:
                    del entry["path"]                                # where the server keeps it is nobody's business
            out.append(entry)
        return out

    @property
    def hosted_repos(self) -> "hosting.HostedRepos":
        return hosting.HostedRepos(self.settings.hosted_dir or None)

    def hosted(self, user: dict | None = None) -> dict:
        repos, seen = [], set()
        for owner, name in self.hosted_repos.names():
            if self.accounts is not None and not self.accounts.can_read(user, owner, name):
                continue
            try:
                entry = self.hosted_repos.describe(owner, name)
            except GitError:
                continue
            if self.accounts is not None:
                entry["visibility"] = self.accounts.visibility(owner, name)
                entry["mine"] = self.accounts.can_write(user, owner)
            seen.add(entry["full_name"])
            repos.append(entry)
        pushes = [p for p in list(hosting.PUSHES) if self.accounts is None or p["repo"] in seen]
        return {"repos": repos, "pushes": pushes, "token_required": bool(self.settings.api_token) and self.accounts is None}

    def browse(self, owner: str, name: str, what: str, query: dict) -> dict:
        repo = self.hosted_repos.open(owner, name)
        ref = query.get("ref", "")
        if what == "tree":
            return browse.tree(repo, ref, query.get("path", ""))
        if what == "file":
            return browse.file(repo, ref, query.get("path", ""))
        if what == "map":
            return browse.overview(repo, ref)
        if what == "commits":
            skip = query.get("skip", "0")
            return browse.commits(repo, ref, int(skip) if skip.isdigit() else 0)
        if not query.get("sha"):
            raise GitError("say which commit: ?sha=...")
        return browse.commit(repo, query["sha"])

    def set_visibility(self, user: dict, owner: str, name: str, visibility: str) -> dict:
        owner, name = self.canonical(owner, name)
        self.hosted_repos.open(owner, name)
        self.accounts.set_visibility(owner, name, visibility)
        return {"full_name": f"{owner}/{name}", "visibility": visibility}

    def review_pushed(self, owner: str, name: str, updates: list[dict]) -> None:
        branches = [u for u in updates if u["ref"].startswith("refs/heads/") and u["new"] != hosting.ZERO_SHA]
        if not self.settings.auto_review or not branches:
            return
        path = self.hosted_repos.path(owner, name)
        newest = branches[-1]["new"]
        with hosting._locks_guard:
            lock = self._review_locks.setdefault(path, threading.Lock())

        def work():
            try:
                with lock:                                        # two quick pushes: one after the other
                    pipeline.start_review(path, newest, settings=self.settings)
            except Exception as exc:                              # the push succeeded; say why no review came
                sys.stderr.write(f"review of {owner}/{name} did not start: {type(exc).__name__}: {exc}\n")
            finally:
                if pipeline.has_runtime(self.settings):
                    self.rt.store.close()                         # this thread's own database connection

        thread = threading.Thread(target=work, daemon=True, name=f"push-review-{owner}-{name}")
        self._reviewing = [t for t in self._reviewing if t.is_alive()] + [thread]
        thread.start()

    def wait_for_reviews(self, timeout: float = 60) -> None:
        for thread in list(self._reviewing):
            thread.join(timeout)

    def limit_problem(self, owner: str, incoming: int = 0, new_repo: bool = False) -> str | None:
        """Storage limits for everyone but the admin, on a server that strangers can reach."""
        s = self.settings
        if self.accounts is None or not (s.open_signup or s.trust_proxy):
            return None
        user = self.accounts.user(owner)
        if user and user["admin"]:
            return None
        return limits.storage_problem(s, self.hosted_repos.root, owner, incoming, new_repo)

    def new_hosted(self, owner: str, name: str) -> None:
        """Keep new repositories private even if a public one with that name was deleted externally."""
        self.hosted_repos.create(owner, name)
        if self.accounts is not None:
            self.accounts.forget_access(owner, name)

    def create_hosted(self, owner: str, name: str) -> dict:
        self.new_hosted(owner, name)
        return self.hosted_repos.describe(owner, name)

    def delete_hosted(self, owner: str, name: str, confirm: str) -> dict:
        """Require the caller to identify the repository before deleting it."""
        name = hosting.clean_repo_name(name)
        if confirm != f"{owner}/{name}":
            raise GitError(f"to delete it, send confirm: {owner}/{name}")
        folder = self.hosted_repos.path(owner, name)
        self.hosted_repos.delete(owner, name)
        for record in self.rt.store.repos():                        # its saved reviews go with it
            if os.path.normcase(record["path"]) == os.path.normcase(folder):
                self.rt.store.forget_repo(record["id"])
        if self.accounts is not None:
            self.accounts.forget_access(owner, name)
        return {"deleted": f"{owner}/{name}"}

    def forget(self, repo_id: str) -> dict:
        if repo_id not in {r["id"] for r in self.rt.store.repos()}:
            raise KeyError(repo_id)
        self.rt.store.forget_repo(repo_id)
        return {"forgotten": repo_id}

    def runs(self, repo: str) -> list[dict]:
        return self.rt.store.runs(repo, 30)

    def report(self, run: str, include_dismissed: bool = False) -> dict | None:
        return run_report(self.rt.store, run, include_dismissed)

    def source(self, run: str, path: str) -> dict | None:
        from .repo import Repository
        review = self.rt.store.get_review(run, path)
        row = self.rt.store.get_run(run)
        repo = next((r for r in self.rt.store.repos() if row and r["id"] == row["repo"]), None)
        if not review or not repo:
            return None
        text = Repository(repo["path"]).objects.read(review["blob"])[1].decode("utf-8", errors="replace")
        return {"path": path, "text": text}

    def start(self, repo_id: str, body: dict) -> dict:
        repo = next((r for r in self.rt.store.repos() if r["id"] == repo_id), None)
        if repo is None:
            raise KeyError(repo_id)
        rev, force = str(body.get("rev") or "HEAD"), bool(body.get("force"))
        if not force:
            same = self._already_reviewed(repo, rev)
            if same is not None:                         # nothing new to look at: show the review that is already there
                return same
        return pipeline.start_review(repo["path"], rev, force=force,
                                     executor=str(body.get("executor") or "auto"), settings=self.settings)

    def _already_reviewed(self, repo: dict, rev: str) -> dict | None:
        return pipeline.already_reviewed(self.rt.store, repo["path"], repo["id"], rev)

    def webhook(self, event: str, payload: dict) -> tuple[int, dict]:
        if event == "ping":
            return 200, {"status": "pong"}
        if event != "push":
            return 202, {"status": "ignored", "reason": f"event '{event}' is not used"}
        delivery = {"id": uuid.uuid4().hex[:8], "at": time.time(), "repo": (payload.get("repository") or {}).get("full_name", "?"),
                    "ref": payload.get("ref", ""), "after": (payload.get("after") or "")[:10], "result": {"status": "working"}}
        DELIVERIES.appendleft(delivery)

        def work():
            try:
                delivery["result"] = triggers.handle_push(payload, self.settings)
            except Exception as exc:                            # never let a bad push kill the server
                delivery["result"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}
        threading.Thread(target=work, daemon=True, name="webhook").start()
        return 202, {"status": "accepted", "delivery": delivery["id"]}


def make_handler(api: Api, bound_host: str):
    accounts = api.accounts
    token = "" if accounts else api.settings.api_token           # with accounts, people sign in instead
    secret = api.settings.webhook_secret
    local_only = _is_loopback(bound_host) or (api.settings.local_only and not token)
    # Extra names this computer answers to, e.g. "code-hunter" after adding `127.0.0.1 code-hunter` to the hosts file.
    allowed_hosts = LOCAL_HOSTS | {h.strip().lower() for h in os.environ.get("CODEHUNTER_ALLOWED_HOSTS", "").split(",") if h.strip()}

    class Handler(BaseHTTPRequestHandler):
        server_version = "CodeHunter"
        timeout = 120                                             # a silent connection does not keep a thread for ever

        def log_message(self, fmt, *args):
            if os.environ.get("CODEHUNTER_ACCESS_LOG"):
                sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def _send(self, status: int, body: bytes, kind: str = "application/json", extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if kind.startswith("text/html"):
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, data, extra: dict | None = None):
            self._send(status, json.dumps(data, default=str).encode(), extra=extra)

        def finish(self):
            try:
                super().finish()
            finally:
                if accounts:
                    accounts.close()                              # this request's own database connection

        def _host_ok(self) -> bool:
            if accounts or not local_only:
                return True
            raw = self.headers.get("Host") or ""
            host = raw[:raw.index("]") + 1] if raw.startswith("[") else raw.split(":")[0]
            return host.lower() in allowed_hosts

        def _from_this_computer(self) -> bool:
            raw = (self.headers.get("Host") or "").lower()
            host = raw[:raw.index("]") + 1] if raw.startswith("[") and "]" in raw else raw.split(":")[0]
            proxied = any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Forwarded-Host", "Cf-Connecting-Ip", "Forwarded"))
            return host in ("localhost", "127.0.0.1", "[::1]") and not proxied

        def _from_another_site(self) -> bool:
            return (self.headers.get("Sec-Fetch-Site") or "none") not in ("none", "same-origin")

        def _caller(self) -> str:
            """Trust forwarded client addresses only from a configured nearby proxy."""
            peer = self.client_address[0]
            if not api.settings.trust_proxy:
                return peer
            forwarded = ",".join(self.headers.get_all("X-Forwarded-For") or []).split(",")[-1].strip()
            try:
                near = ipaddress.ip_address(peer).is_private      # the proxy is a neighbour, never a stranger
            except ValueError:
                near = False
            return forwarded[:64] if near and forwarded else peer

        def _cookie(self) -> str:
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE:
                    return value
            return ""

        def _session_header(self, value: str, age: int) -> dict:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https" else ""
            return {"Set-Cookie": f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}"}

        def _who(self) -> tuple[dict | None, str]:
            given = self.headers.get("Authorization", "")
            if given.startswith("Bearer "):
                user = accounts.token_user(given[7:].strip())
                if not user:
                    raise AccountError("that access token does not work (deleted, or mistyped)", 401)
                return user, "token"
            if given.startswith("Basic "):
                try:
                    name, _, password = base64.b64decode(given[6:]).decode("utf-8").partition(":")
                except (ValueError, UnicodeDecodeError):
                    raise AccountError("that sign-in could not be read", 401) from None
                user = accounts.token_user(password)
                if user:
                    return user, "token"
                return accounts.verify(name, password, self._caller()), "password"
            return accounts.session_user(self._cookie()), "cookie"

        def _git_authorized(self) -> bool:
            if not token:
                return True
            given = self.headers.get("Authorization", "")
            if given.startswith("Bearer "):
                return hmac.compare_digest(given[7:], token)
            if given.startswith("Basic "):
                try:
                    password = base64.b64decode(given[6:]).decode("utf-8").partition(":")[2]
                except (ValueError, UnicodeDecodeError):
                    return False
                return hmac.compare_digest(password, token)
            return False

        def _git_text(self, status: int, text: str, extra: dict | None = None):
            self._send(status, (text + "\n").encode(), "text/plain; charset=utf-8", extra)

        def _git_refused(self, owner: str, name: str, service: str) -> bool:
            ask = {"WWW-Authenticate": 'Basic realm="hunt"'}
            try:
                user, _ = self._who() if self.headers.get("Authorization") else (None, "")
            except AccountError as exc:
                self._git_text(exc.status, str(exc), ask if exc.status == 401 else None)
                return True
            write = service == "git-receive-pack"
            exists = api.hosted_repos.exists(owner, name)
            if write and accounts.can_write(user, owner):
                return False
            if not write and exists and accounts.can_read(user, owner, name):
                return False
            if not user:                                  # the same answer whether or not it exists
                self._git_text(401, "sign in to use this repository (hunt login)", ask)
            elif write and (not exists or accounts.can_read(user, owner, name)):
                self._git_text(403, f"you are signed in as {user['name']} and can only push to your own repositories: "
                                    f"<server>/{user['name']}/<name>")
            else:
                self._git_text(404, "repository not found")
            return True

        def _git_get(self, owner: str, name: str, what: str, query: dict):
            service = query.get("service", "")
            if what != "info/refs" or service not in ("git-upload-pack", "git-receive-pack"):
                return self._git_text(403, "only the smart HTTP protocol is supported")
            if not self._git_authorized():
                return self._git_text(401, "authentication required: use the token as the password",
                                      {"WWW-Authenticate": 'Basic realm="hunt"'})
            hosted = api.hosted_repos
            try:
                owner, name = api.canonical(owner, name)
                if accounts:
                    hosted.path(owner, name)                      # refuse odd names before anything else
                    if self._git_refused(owner, name, service):
                        return None
                if not hosted.exists(owner, name):
                    if service != "git-receive-pack":
                        return self._git_text(404, "repository not found")
                    problem = api.limit_problem(owner, new_repo=True)
                    if problem:
                        return self._git_text(403, problem)
                    with hosted.lock(owner, name):               # the first push makes the repository
                        if not hosted.exists(owner, name):
                            api.new_hosted(owner, name)
                repo = hosted.open(owner, name)
                body = hosting.advertise(repo, service)
            except GitError as exc:
                return self._git_text(404 if "not a valid" in str(exc) or "not found" in str(exc) else 409, str(exc))
            self._send(200, body, f"application/x-{service}-advertisement", {"Cache-Control": "no-cache"})

        def _git_post(self, owner: str, name: str, what: str):
            service = what
            if service not in ("git-upload-pack", "git-receive-pack"):
                return self._git_text(404, "not found")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != f"application/x-{service}-request":
                return self._git_text(415, f"send Content-Type: application/x-{service}-request")
            if not self._git_authorized():
                return self._git_text(401, "authentication required: use the token as the password",
                                      {"WWW-Authenticate": 'Basic realm="hunt"'})
            hosted = api.hosted_repos
            try:
                owner, name = api.canonical(owner, name)
                if accounts:
                    hosted.path(owner, name)
                    if self._git_refused(owner, name, service):
                        self.close_connection = True              # the body was not read
                        return None
                # what a clone or pull asks for is small; only a push is large (and needs you to be signed in)
                limit = hosting.MAX_PUSH_BYTES if service == "git-receive-pack" else min(hosting.MAX_PUSH_BYTES, 20 * 1024 * 1024)
                body = hosting.read_request_body(self.rfile, self.headers, limit)
                repo = hosted.open(owner, name)
                if service == "git-upload-pack":
                    result = hosting.upload_pack(repo, body)
                else:
                    problem = api.limit_problem(owner, incoming=len(body))
                    if problem:
                        return self._git_text(413, problem)
                    who = self.address_string()
                    with hosted.lock(owner, name):
                        result, accepted = hosting.receive_pack(repo, body, who)
                    hosting.record_push(f"{owner}/{hosting.clean_repo_name(name)}", accepted, who)
                    api.review_pushed(owner, name, accepted)
            except GitError as exc:
                text = str(exc)
                status = 413 if "too large" in text else 404 if "not found" in text or "not a valid" in text else 400
                return self._git_text(status, text)
            self._send(200, result, f"application/x-{service}-result", {"Cache-Control": "no-cache"})

        def _authorized(self) -> bool:
            if not token:
                return True
            given = self.headers.get("Authorization", "")
            return given.startswith("Bearer ") and hmac.compare_digest(given[7:], token)

        def _body(self) -> bytes | None:
            try:
                return hosting.read_request_body(self.rfile, self.headers, MAX_BODY)
            except GitError:
                return None

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._host_ok():
                return self._json(403, {"error": "unexpected Host header"})
            url = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            path = url.path
            git = GIT_PATH.fullmatch(path)
            if git:
                if self._from_another_site():
                    return self._git_text(403, "a page on another site may not use this server")
                try:
                    return self._git_get(git.group(1), git.group(2), git.group(3), query)
                except Exception as exc:
                    return self._git_text(500, f"{type(exc).__name__}: {exc}"[:300])
            try:
                if path == "/api/health":
                    return self._json(200, {"ok": True})
                if path.startswith("/api/"):
                    if accounts:
                        return self._api_get(path, query, *self._who())
                    if not self._authorized():
                        return self._json(401, {"error": "this server needs an Authorization: Bearer token"})
                    return self._api_get(path, query)
                return self._static(path)
            except AccountError as exc:
                return self._json(exc.status, {"error": str(exc)})
            except Exception as exc:                                  # report, do not crash the server thread
                return self._json(500, {"error": f"{type(exc).__name__}: {exc}"[:300]})

        def _api_get(self, path: str, query: dict, user: dict | None = None, how: str = ""):
            if path == "/api/config":
                return self._json(200, api.config(user))
            if path == "/api/tokens" and accounts:
                if not user:
                    return self._json(401, {"error": NOT_SIGNED_IN})
                if how != "cookie":
                    return self._json(403, {"error": "sign in on the web page to change account settings"})
                return self._json(200, accounts.tokens(user))
            if path == "/api/repos":
                return self._json(200, api.repos(user))
            m = re.fullmatch(r"/api/repos/([^/]+)/runs", path)
            if m:
                record = api.record(m.group(1)) if accounts else None
                if accounts and not (record and api.allowed(user, record)):
                    return self._json(404, {"error": "unknown repository"})
                return self._json(200, api.runs(m.group(1)))
            if accounts:
                m = re.match(r"/api/runs/([0-9a-f]+)(?:/|$)", path)
                if m:
                    record = api.run_record(m.group(1))
                    if not (record and api.allowed(user, record)):
                        return self._json(404, {"error": "no such run"})
            m = re.fullmatch(r"/api/runs/([0-9a-f]+)", path)
            if m:
                rep = api.report(m.group(1), query.get("all") == "1")
                return self._json(200, rep) if rep else self._json(404, {"error": "no such run"})
            m = re.fullmatch(r"/api/runs/([0-9a-f]+)/source", path)
            if m:
                src = api.source(m.group(1), query.get("path", ""))
                return self._json(200, src) if src else self._json(404, {"error": "that file was not part of this run"})
            if path == "/api/webhook/deliveries":
                if accounts and not (user and user["admin"]):
                    return self._json(404, {"error": "no such endpoint"})
                return self._json(200, list(DELIVERIES))
            if path == "/api/hosted":
                return self._json(200, api.hosted(user))
            m = re.fullmatch(r"/api/hosted/([^/]+)/([^/]+)/(tree|file|commits|commit|map)", path)
            if m:
                try:
                    owner, name = unquote(m.group(1)), unquote(m.group(2))
                    if accounts:
                        owner, name = api.canonical(owner, name)
                        if not (api.hosted_repos.exists(owner, name) and accounts.can_read(user, owner, name)):
                            return self._json(404, {"error": f"repository '{owner}/{name}' not found"})
                    return self._json(200, api.browse(owner, name, m.group(3), query))
                except GitError as exc:
                    return self._json(404, {"error": str(exc)})
            return self._json(404, {"error": "no such endpoint"})

        def do_POST(self):
            path = urlparse(self.path).path
            # GitHub reaches the webhook under a public name; its signature protects it, not the Host header.
            if path != "/webhook/github" and not self._host_ok():
                return self._json(403, {"error": "unexpected Host header"})
            git = GIT_PATH.fullmatch(path)
            if git:
                if self._from_another_site():
                    return self._git_text(403, "a page on another site may not use this server")
                try:
                    return self._git_post(git.group(1), git.group(2), git.group(3))
                except Exception as exc:
                    return self._git_text(500, f"{type(exc).__name__}: {exc}"[:300])
            body = self._body()
            if body is None:
                return self._json(413, {"error": "request body too large"})
            try:
                if path == "/webhook/github":
                    if not secret:
                        return self._json(503, {"error": "the webhook is off: set CODEHUNTER_WEBHOOK_SECRET"})
                    if not triggers.verify_signature(secret, body, self.headers.get("X-Hub-Signature-256")):
                        return self._json(401, {"error": "bad signature"})
                    payload = json.loads(body or b"{}")
                    status, data = api.webhook(self.headers.get("X-GitHub-Event", ""), payload)
                    return self._json(status, data)
                if not path.startswith("/api/"):
                    return self._json(404, {"error": "no such endpoint"})
                if not accounts and not self._authorized():
                    return self._json(401, {"error": "this server needs an Authorization: Bearer token"})
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._json(415, {"error": "send Content-Type: application/json"})
                if accounts and self._from_another_site():
                    return self._json(403, {"error": "a page on another site may not use this server"})
                data = json.loads(body or b"{}")
                if not isinstance(data, dict):
                    return self._json(400, {"error": "the body must be a JSON object"})
                if accounts and self._account_post(path, data):
                    return None
                if path == "/api/hosted":
                    try:
                        return self._json(201, api.create_hosted(str(data.get("owner") or ""), str(data.get("name") or "")))
                    except GitError as exc:
                        return self._json(400, {"error": str(exc)})
                m = re.fullmatch(r"/api/hosted/([^/]+)/([^/]+)/delete", path)
                if m:
                    try:
                        return self._json(200, api.delete_hosted(unquote(m.group(1)), unquote(m.group(2)), str(data.get("confirm") or "")))
                    except GitError as exc:
                        return self._json(400, {"error": str(exc)})
                m = re.fullmatch(r"/api/repos/([^/]+)/forget", path)
                if m:
                    try:
                        return self._json(200, api.forget(unquote(m.group(1))))
                    except KeyError:
                        return self._json(404, {"error": "unknown repository"})
                m = re.fullmatch(r"/api/repos/([^/]+)/review", path)
                if m:
                    try:
                        return self._json(202, api.start(m.group(1), data))
                    except KeyError:
                        return self._json(404, {"error": "unknown repository"})
                return self._json(404, {"error": "no such endpoint"})
            except json.JSONDecodeError:
                return self._json(400, {"error": "the body is not valid JSON"})
            except AccountError as exc:
                return self._json(exc.status, {"error": str(exc)})
            except Exception as exc:
                return self._json(500, {"error": f"{type(exc).__name__}: {exc}"[:300]})

        def _account_post(self, path: str, data: dict) -> bool:
            def answer(status: int, body, extra: dict | None = None) -> bool:
                self._json(status, body, extra)
                return True

            text = lambda key: data.get(key) if isinstance(data.get(key), str) else ""
            if path in ("/api/signup", "/api/login"):
                if path == "/api/signup":
                    # Without an invite code, a shared address must not let a stranger make an account (or claim yours).
                    if not (api.settings.signup_code or api.settings.open_signup or self._from_this_computer()):
                        return answer(403, {"error": "new accounts can only be made on the computer that runs this server, "
                                                     "until an invite code is set (CODEHUNTER_SIGNUP_CODE) "
                                                     "or sign-up is opened (CODEHUNTER_SIGNUP=open)"})
                    caller, stamp = self._caller(), None
                    if api.settings.open_signup:
                        stamp = api.signups.take(caller)
                        if stamp is None:
                            return answer(429, {"error": "too many new accounts from your network; try again in an hour"})
                    try:
                        user = accounts.register(text("username"), text("password"), text("code"), caller)
                    except Exception:
                        if stamp is not None:
                            api.signups.give_back(caller, stamp)
                        raise
                else:
                    user = accounts.verify(text("username"), text("password"), self._caller())
                session = accounts.start_session(user)
                return answer(201 if path == "/api/signup" else 200, {"user": {"name": user["name"], "admin": user["admin"]}},
                              self._session_header(session, SESSION_SECONDS))
            if path == "/api/tokens/login":                       # `hunt login`: a password once, then a token
                user = accounts.verify(text("username"), text("password"), self._caller())
                _, secret_token = accounts.create_token(user, text("label") or "hunt")
                return answer(201, {"username": user["name"], "token": secret_token})
            user, how = self._who()
            if path == "/api/logout":
                if how == "token":
                    accounts.revoke(self.headers.get("Authorization", "")[7:].strip())
                else:
                    accounts.end_session(self._cookie())
                return answer(200, {"ok": True}, None if how == "token" else self._session_header("", 0))
            if not user:
                return answer(401, {"error": NOT_SIGNED_IN})
            # Account settings are for the person at the web page, not for a token that may have leaked.
            m = re.fullmatch(r"/api/tokens/([0-9a-f]+)/delete", path)
            if path == "/api/password" or m:
                if how != "cookie":
                    return answer(403, {"error": "sign in on the web page to change account settings"})
                if m:
                    accounts.delete_token(user, m.group(1))
                    return answer(200, {"ok": True})
                accounts.change_password(user, text("old"), text("new"), self._caller())
                return answer(200, {"ok": True}, self._session_header(accounts.start_session(user), SESSION_SECONDS))
            if path == "/api/hosted":                             # your repositories live under your name
                try:
                    owner, name = api.canonical(user["name"], text("name"))
                    visibility = text("visibility") or "private"
                    if visibility not in ("public", "private"):
                        return answer(400, {"error": "visibility is 'public' or 'private'"})
                    if api.hosted_repos.exists(owner, name):
                        return answer(400, {"error": f"you already have a repository called {name}"})
                    problem = api.limit_problem(owner, new_repo=True)
                    if problem:
                        return answer(403, {"error": problem})
                    made = api.create_hosted(owner, name)
                    accounts.set_visibility(owner, name, visibility)
                except GitError as exc:
                    return answer(400, {"error": str(exc)})
                return answer(201, {**made, "visibility": visibility, "mine": True})
            m = re.fullmatch(r"/api/hosted/([^/]+)/([^/]+)/(delete|visibility)", path)
            if m:
                owner, name = unquote(m.group(1)), unquote(m.group(2))
                try:
                    if not accounts.can_write(user, owner):
                        readable = api.hosted_repos.exists(owner, name) and accounts.can_read(user, owner, name)
                        return answer(403 if readable else 404, {"error": "only its owner can do that" if readable else "not found"})
                    if m.group(3) == "visibility":
                        return answer(200, api.set_visibility(user, owner, name, text("visibility")))
                except GitError as exc:
                    return answer(404, {"error": str(exc)})
                return False                                      # delete: the normal code does it
            m = re.fullmatch(r"/api/repos/([^/]+)/(forget|review)", path)
            if m:
                record = api.record(unquote(m.group(1)))
                if not (record and api.allowed(user, record)):
                    return answer(404, {"error": "unknown repository"})
                if not api.allowed(user, record, write=True):
                    return answer(403, {"error": "only its owner can do that"})
                return False
            return answer(404, {"error": "no such endpoint"})

        def _static(self, path: str):
            rel = "index.html" if path in ("/", "") else os.path.normpath(path.lstrip("/"))
            full = os.path.realpath(os.path.join(WEB_DIST, rel))
            root = os.path.realpath(WEB_DIST)
            if not (full == root or full.startswith(root + os.sep)) or not os.path.isfile(full):
                full = os.path.join(root, "index.html")             # single-page app: unknown paths show the app
                if not os.path.isfile(full):
                    return self._send(503, b"The dashboard files are missing (codehunter/web/dist). Rebuild with: cd codehunter/web && npm install && npm run build",
                                      "text/plain; charset=utf-8")
            with open(full, "rb") as f:
                data = f.read()
            kind = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if kind.startswith("text/") or kind in ("application/javascript", "application/json"):
                kind += "; charset=utf-8"
            self._send(200, data, kind, {"Cache-Control": "no-cache" if full.endswith(".html") else "public, max-age=3600"})

    return Handler


def create_server(host: str, port: int, settings: Settings | None = None) -> ThreadingHTTPServer:
    s = settings or Settings.from_env()
    if not _is_loopback(host) and not s.api_token and not s.local_only and not s.accounts:
        raise SystemExit("refusing to listen on a network address without a password: the dashboard shows your source code.\n"
                         "Set CODEHUNTER_API_TOKEN to a long random string first (and give the same string to the dashboard when it asks).\n"
                         "If only this computer can reach it (a container port published on 127.0.0.1), set CODEHUNTER_LOCAL_ONLY=1.")
    api = Api(s)
    server = ThreadingHTTPServer((host, port), make_handler(api, host))
    server.daemon_threads = True
    server.api = api                                         # for tests and the self-test
    return server


def serve(host: str = "127.0.0.1", port: int = 8765) -> int:
    server = create_server(host, port)
    local = Settings.from_env()
    shown = "localhost" if host in ("127.0.0.1", "::1") or (local.local_only and (local.accounts or not local.api_token)) else host
    print(f"CodeHunter dashboard: http://{shown}:{server.server_address[1]}   (Ctrl+C to stop)", flush=True)
    s = Settings.from_env()
    print(f"  webhook: {'POST /webhook/github is on' if s.webhook_secret else 'off (set CODEHUNTER_WEBHOOK_SECRET to turn it on)'}"
          f"   {'accounts: people sign up and log in' if s.accounts else 'token: ' + ('required' if s.api_token else 'not needed (this computer only)')}", flush=True)
    print(f"  your own Git server is on: repositories are at http://{shown}:{server.server_address[1]}/<owner>/<name>"
          f"   (kept in {s.hosted_dir})", flush=True)
    print(f"    push one:  hunt remote add origin http://{shown}:{server.server_address[1]}/Isai/demo   then   hunt push -u origin main", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0
