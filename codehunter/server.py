"""The web server: JSON API, the React dashboard, and the GitHub webhook. Standard library only.

    hunt serve                     http://127.0.0.1:8765  (this computer only)
    hunt serve --host 0.0.0.0      reachable from other machines: requires CODEHUNTER_API_TOKEN

Safety rules:
* Bound to this computer only, a request must carry a Host header of localhost/127.0.0.1/[::1] (blocks DNS
  rebinding) and writes need ``Content-Type: application/json`` (a web page on another site cannot send that
  without a CORS preflight, which this server never allows).
* Bound to anything else, every API call needs ``Authorization: Bearer <CODEHUNTER_API_TOKEN>``; the server
  refuses to start without one, because the dashboard shows your source code.
* ``/webhook/github`` needs a valid ``X-Hub-Signature-256`` for CODEHUNTER_WEBHOOK_SECRET and answers at once
  (202); the fetch and the review run in the background.
"""

from __future__ import annotations

import base64
import hmac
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
from urllib.parse import parse_qs, urlparse

from . import hosting, pipeline, triggers
from .errors import GitError
from .settings import Settings
from .report import run_report

WEB_DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "dist")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
MAX_BODY = 5 * 1024 * 1024
DELIVERIES: deque = deque(maxlen=50)
GIT_PATH = re.compile(r"/([^/]+)/([^/]+)/(info/refs|git-upload-pack|git-receive-pack)")


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


class Api:
    """The logic behind every route, separate from HTTP so it can be tested directly."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._workers = (0.0, [])

    @property
    def rt(self):
        return pipeline.get_runtime(self.settings)

    def workers(self) -> list[str]:
        at, cached = self._workers
        if time.time() - at > 10:
            cached = pipeline.workers_online(timeout=0.8) if pipeline.broker_up(self.settings.redis_url, 0.5) else []
            self._workers = (time.time(), cached)
        return cached

    def config(self) -> dict:
        from . import __version__
        s = self.settings
        return {"version": __version__, "database": self.rt.store.kind, "embedder": self.rt.embedder.name,
                "reviewer": "model:" + s.chat_model if self.rt.llm is not None else "offline",
                "workers": self.workers(), "webhook": bool(s.webhook_secret), "token_required": bool(s.api_token)}

    def repos(self) -> list[dict]:
        out = []
        for r in self.rt.store.repos():
            latest = self.rt.store.latest_run(r["id"])
            out.append({**r, "files": self.rt.store.counts(r["id"])["files"], "latest": latest})
        return out

    @property
    def hosted_repos(self) -> "hosting.HostedRepos":
        return hosting.HostedRepos(self.settings.hosted_dir or None)

    def hosted(self) -> dict:
        """The repositories this server hosts (like a GitHub account page), and the newest pushes."""
        repos = []
        for owner, name in self.hosted_repos.names():
            try:
                repos.append(self.hosted_repos.describe(owner, name))
            except GitError:
                continue
        return {"repos": repos, "pushes": list(hosting.PUSHES), "token_required": bool(self.settings.api_token)}

    def create_hosted(self, owner: str, name: str) -> dict:
        self.hosted_repos.create(owner, name)
        return self.hosted_repos.describe(owner, name)

    def runs(self, repo: str) -> list[dict]:
        return self.rt.store.runs(repo, 30)

    def report(self, run: str, include_dismissed: bool = False) -> dict | None:
        return run_report(self.rt.store, run, include_dismissed)

    def source(self, run: str, path: str) -> dict | None:
        """The text of a file as it was in a run. Only paths that the run reviewed can be asked for."""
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
        """The newest run, if it already covers this very commit and finished cleanly (or is still running).

        Clicking "Review now" again without a new commit then adds no duplicate run. ``force`` skips this check."""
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
    token = api.settings.api_token
    secret = api.settings.webhook_secret
    local_only = _is_loopback(bound_host)
    # Extra names this computer answers to, e.g. "code-hunter" after adding `127.0.0.1 code-hunter` to the hosts file.
    allowed_hosts = LOCAL_HOSTS | {h.strip().lower() for h in os.environ.get("CODEHUNTER_ALLOWED_HOSTS", "").split(",") if h.strip()}

    class Handler(BaseHTTPRequestHandler):
        server_version = "CodeHunter"

        def log_message(self, fmt, *args):
            if os.environ.get("CODEHUNTER_ACCESS_LOG"):
                sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        # ---------------------------------------------------------------- plumbing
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

        def _json(self, status: int, data):
            self._send(status, json.dumps(data, default=str).encode())

        def _host_ok(self) -> bool:
            if not local_only:
                return True
            raw = self.headers.get("Host") or ""
            host = raw[:raw.index("]") + 1] if raw.startswith("[") else raw.split(":")[0]
            return host.lower() in allowed_hosts

        # ---------------------------------------------------------------- git (the hosting part)
        def _git_authorized(self) -> bool:
            """Git clients send HTTP Basic (any user name, the token as the password); the API uses Bearer."""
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

        def _git_get(self, owner: str, name: str, what: str, query: dict):
            service = query.get("service", "")
            if what != "info/refs" or service not in ("git-upload-pack", "git-receive-pack"):
                return self._git_text(403, "only the smart HTTP protocol is supported")
            if not self._git_authorized():
                return self._git_text(401, "authentication required: use the token as the password",
                                      {"WWW-Authenticate": 'Basic realm="hunt"'})
            hosted = api.hosted_repos
            try:
                if not hosted.exists(owner, name):
                    if service != "git-receive-pack":
                        return self._git_text(404, "repository not found")
                    with hosted.lock(owner, name):               # the first push makes the repository
                        if not hosted.exists(owner, name):
                            hosted.create(owner, name)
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
                body = hosting.read_request_body(self.rfile, self.headers)
                repo = hosted.open(owner, name)
                if service == "git-upload-pack":
                    result = hosting.upload_pack(repo, body)
                else:
                    who = self.address_string()
                    with hosted.lock(owner, name):
                        result, accepted = hosting.receive_pack(repo, body, who)
                    hosting.record_push(f"{owner}/{hosting.clean_repo_name(name)}", accepted, who)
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
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            return self.rfile.read(length) if 0 <= length <= MAX_BODY else None

        # ---------------------------------------------------------------- routing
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
                try:
                    return self._git_get(git.group(1), git.group(2), git.group(3), query)
                except Exception as exc:
                    return self._git_text(500, f"{type(exc).__name__}: {exc}"[:300])
            try:
                if path == "/api/health":
                    return self._json(200, {"ok": True})
                if path.startswith("/api/"):
                    if not self._authorized():
                        return self._json(401, {"error": "this server needs an Authorization: Bearer token"})
                    return self._api_get(path, query)
                return self._static(path)
            except Exception as exc:                                  # report, do not crash the server thread
                return self._json(500, {"error": f"{type(exc).__name__}: {exc}"[:300]})

        def _api_get(self, path: str, query: dict):
            if path == "/api/config":
                return self._json(200, api.config())
            if path == "/api/repos":
                return self._json(200, api.repos())
            m = re.fullmatch(r"/api/repos/([^/]+)/runs", path)
            if m:
                return self._json(200, api.runs(m.group(1)))
            m = re.fullmatch(r"/api/runs/([0-9a-f]+)", path)
            if m:
                rep = api.report(m.group(1), query.get("all") == "1")
                return self._json(200, rep) if rep else self._json(404, {"error": "no such run"})
            m = re.fullmatch(r"/api/runs/([0-9a-f]+)/source", path)
            if m:
                src = api.source(m.group(1), query.get("path", ""))
                return self._json(200, src) if src else self._json(404, {"error": "that file was not part of this run"})
            if path == "/api/webhook/deliveries":
                return self._json(200, list(DELIVERIES))
            if path == "/api/hosted":
                return self._json(200, api.hosted())
            return self._json(404, {"error": "no such endpoint"})

        def do_POST(self):
            if not self._host_ok():
                return self._json(403, {"error": "unexpected Host header"})
            path = urlparse(self.path).path
            git = GIT_PATH.fullmatch(path)
            if git:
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
                if not self._authorized():
                    return self._json(401, {"error": "this server needs an Authorization: Bearer token"})
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._json(415, {"error": "send Content-Type: application/json"})
                data = json.loads(body or b"{}")
                if path == "/api/hosted":
                    try:
                        return self._json(201, api.create_hosted(str(data.get("owner") or ""), str(data.get("name") or "")))
                    except GitError as exc:
                        return self._json(400, {"error": str(exc)})
                m = re.fullmatch(r"/api/repos/([^/]+)/review", path)
                if m:
                    try:
                        return self._json(202, api.start(m.group(1), data))
                    except KeyError:
                        return self._json(404, {"error": "unknown repository"})
                return self._json(404, {"error": "no such endpoint"})
            except json.JSONDecodeError:
                return self._json(400, {"error": "the body is not valid JSON"})
            except Exception as exc:
                return self._json(500, {"error": f"{type(exc).__name__}: {exc}"[:300]})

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
    if not _is_loopback(host) and not s.api_token:
        raise SystemExit("refusing to listen on a network address without a password: the dashboard shows your source code.\n"
                         "Set CODEHUNTER_API_TOKEN to a long random string first (and give the same string to the dashboard when it asks).")
    server = ThreadingHTTPServer((host, port), make_handler(Api(s), host))
    server.daemon_threads = True
    return server


def serve(host: str = "127.0.0.1", port: int = 8765) -> int:
    server = create_server(host, port)
    shown = "localhost" if host in ("127.0.0.1", "::1") else host
    print(f"CodeHunter dashboard: http://{shown}:{server.server_address[1]}   (Ctrl+C to stop)", flush=True)
    s = Settings.from_env()
    print(f"  webhook: {'POST /webhook/github is on' if s.webhook_secret else 'off (set CODEHUNTER_WEBHOOK_SECRET to turn it on)'}"
          f"   token: {'required' if s.api_token else 'not needed (this computer only)'}", flush=True)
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
