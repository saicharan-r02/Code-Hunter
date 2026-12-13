"""A stand-in Ollama server for tests: answers /api/tags, /api/chat and /api/embed, optionally slowly."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class OllamaBase(BaseHTTPRequestHandler):
    """What every stand-in Ollama shares: silence, a JSON/NDJSON reply helper, and GET /api/tags (the installed models)."""
    models: tuple = ()

    def log_message(self, *args):
        pass

    def _send(self, body: bytes, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self._send(json.dumps({"models": [{"name": m} for m in self.models]}).encode())
        else:
            self.send_error(404)


def start(delay: float = 0.0, models=("qwen2.5-coder:7b",)):
    """Returns (server, url, calls) where calls collects (path, payload) for every POST."""
    calls = []
    lock = threading.Lock()

    class Handler(OllamaBase):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                calls.append((self.path, payload))
            if self.path != "/api/chat":
                self.send_error(404)
                return
            time.sleep(delay)                                    # a slow model
            system, user = payload["messages"][0]["content"], payload["messages"][-1]["content"]
            if "static analyser" in system:
                ids = [int(line.split()[1].rstrip(":")) for line in user.splitlines() if line.startswith("id ")]
                answer = {"verdicts": [{"id": i, "real": True, "reason": "checked by the stand-in model"} for i in ids]}
            elif "groups of similar code" in system:
                answer = {"verdicts": [{"id": 0, "worth": True, "reason": "same logic twice"}]}
            else:
                answer = {"name": "shared_helper", "docstring": "Shared logic."}
            text = json.dumps(answer)
            chunk = {"model": payload["model"], "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": text},
                     "done": True, "done_reason": "stop", "total_duration": 1, "prompt_eval_count": 5, "eval_count": 5}
            self._send((json.dumps(chunk) + "\n").encode(), "application/x-ndjson")

    Handler.models = tuple(models)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", calls
