"""A throw-away smart-HTTP git server for tests, powered by real ``git http-backend``.

Serving our clones from git's own server code means the protocol we implement is
checked against the reference implementation - with no internet needed.
"""

from __future__ import annotations

import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Real git starts "git maintenance run --auto" after commit, merge, fetch, receive-pack and more. Since git 2.48 that job
# detaches, so a file like objects/maintenance.lock can appear and vanish a moment AFTER the command has returned.
# A test that compares a folder before and after must not race with it (the macOS runner did: 4 tests failed
# although hunt had not touched the folder). Every real git the tests start gets these settings.
NO_BACKGROUND_WORK = {
    "GIT_CONFIG_COUNT": "3",
    "GIT_CONFIG_KEY_0": "maintenance.auto", "GIT_CONFIG_VALUE_0": "false",
    "GIT_CONFIG_KEY_1": "gc.auto", "GIT_CONFIG_VALUE_1": "0",
    "GIT_CONFIG_KEY_2": "receive.autogc", "GIT_CONFIG_VALUE_2": "false",
}


class GitHTTPServer:
    def __init__(self, project_root: str, env: dict | None = None,
                 require_auth: tuple[str, str] | None = None):
        self.root = project_root
        self.require_auth = require_auth                 # (user, password) for HTTP Basic, or None
        self.base_env = {k: v for k, v in (env or os.environ).items()}
        self.requests: list[tuple[str, str]] = []        # (method, path) log for assertions
        self.auth_headers: list[str | None] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):                   # keep test output quiet
                pass

            def _cgi(self, method: str):
                path, _, query = self.path.partition("?")
                outer.requests.append((method, self.path))
                user = "tester"
                if outer.require_auth:
                    import base64
                    want = "Basic " + base64.b64encode(":".join(outer.require_auth).encode()).decode()
                    outer.auth_headers.append(self.headers.get("Authorization"))
                    if self.headers.get("Authorization") != want:
                        self.send_response(401)
                        self.send_header("WWW-Authenticate", 'Basic realm="git"')
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    user = outer.require_auth[0]
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                env = {
                    "PATH": os.environ["PATH"], "HOME": outer.base_env.get("HOME", "/tmp"),
                    "GIT_PROJECT_ROOT": outer.root, "GIT_HTTP_EXPORT_ALL": "1",
                    "REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": query,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(body)), "REMOTE_ADDR": "127.0.0.1",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                    "REMOTE_USER": user,                     # lets http-backend accept receive-pack
                    **NO_BACKGROUND_WORK,
                }
                if self.headers.get("Git-Protocol"):
                    env["GIT_PROTOCOL"] = self.headers["Git-Protocol"]
                proc = subprocess.run(["git", "http-backend"], input=body, env=env,
                                      capture_output=True)
                raw = proc.stdout
                sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else b"\n\n"
                head, _, payload = raw.partition(sep)
                status, headers = 200, []
                for line in head.decode("latin-1").splitlines():
                    name, _, value = line.partition(":")
                    if name.lower() == "status":
                        status = int(value.strip().split()[0])
                    elif name:
                        headers.append((name, value.strip()))
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._cgi("GET")

            def do_POST(self):
                self._cgi("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
