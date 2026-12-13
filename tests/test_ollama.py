"""CodeHunter talking to an Ollama server through LangChain, with a stand-in server on 127.0.0.1.

This checks the plumbing (addresses, JSON, streaming, embeddings, what is and is not sent), not the quality of
any real model: no real language model is available in the test environment.
"""

import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer

from fake_ollama import OllamaBase
from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter.repo import Repository                                          # noqa: E402
from codehunter import indexer                                           # noqa: E402
from codehunter.agent import ReviewAgent                                 # noqa: E402
from codehunter.settings import Settings                                   # noqa: E402
from codehunter.embeddings import HashingEmbedder, make_embedder         # noqa: E402
from codehunter.llm import make_chat_model, ask_json                     # noqa: E402
from codehunter.rollup import project_rollup, slice_for                  # noqa: E402
from codehunter.store import Store                                       # noqa: E402

LOG = []
MODELS = ["qwen2.5-coder:7b", "nomic-embed-text:latest"]
EMBEDDER = HashingEmbedder(64)


class FakeOllama(OllamaBase):
    models = tuple(MODELS)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        LOG.append((self.path, payload))
        if self.path == "/api/embed":
            texts = payload["input"] if isinstance(payload["input"], list) else [payload["input"]]
            self._send(json.dumps({"model": payload["model"], "embeddings": EMBEDDER.embed_documents(texts)}).encode())
        elif self.path == "/api/chat":
            system = payload["messages"][0]["content"]
            if "static analyser" in system:
                ids = [int(line.split()[1].rstrip(":")) for line in payload["messages"][-1]["content"].splitlines() if line.startswith("id ")]
                answer = {"verdicts": [{"id": i, "real": True, "reason": "looks genuine"} for i in ids]}
            elif "groups of similar code" in system:
                answer = {"verdicts": [{"id": 0, "worth": True, "reason": "same rule twice"}]}
            else:
                answer = {"name": "weighted_total", "docstring": "Weighted sum."}
            text = json.dumps(answer)
            lines = [{"model": payload["model"], "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": text[:20]}, "done": False},
                     {"model": payload["model"], "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": text[20:]},
                      "done": True, "done_reason": "stop", "total_duration": 1, "prompt_eval_count": 5, "eval_count": 5}]
            self._send(("\n".join(json.dumps(x) for x in lines) + "\n").encode(), "application/x-ndjson")
        else:
            self.send_error(404)


SERVER = {}


def setUpModule():
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(var, None)                                        # a proxy must never sit between us and localhost
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    SERVER["server"], SERVER["url"] = server, f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()


def tearDownModule():
    SERVER["server"].shutdown()


def settings(**kw):
    return Settings(ollama_url=SERVER["url"], llm="auto", embeddings="auto", **kw)


class Wiring(unittest.TestCase):
    def setUp(self):
        LOG.clear()

    def test_auto_picks_the_model_when_the_server_has_it(self):
        llm = make_chat_model(settings())
        self.assertIsNotNone(llm)
        self.assertEqual(llm.model, "qwen2.5-coder:7b")

    def test_auto_stays_offline_when_the_model_was_never_pulled(self):
        self.assertIsNone(make_chat_model(settings(chat_model="not-pulled:1b")))

    def test_chat_goes_through_langchain_and_asks_for_json(self):
        llm = make_chat_model(settings())
        reply, error = ask_json(llm, "You are CodeHunter. static analyser", "id 0: x")
        self.assertEqual(error, "")
        self.assertEqual(reply["verdicts"][0]["reason"], "looks genuine")
        path, payload = next(item for item in LOG if item[0] == "/api/chat")
        self.assertEqual(payload["model"], "qwen2.5-coder:7b")
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["options"]["temperature"], 0)
        self.assertEqual([m["role"] for m in payload["messages"]], ["system", "user"])

    def test_embeddings_come_from_the_ollama_model_when_it_is_available(self):
        emb = make_embedder(settings())
        self.assertEqual(emb.name, "ollama:nomic-embed-text")
        self.assertEqual(emb.dim, 64)
        vectors = emb.embed_documents(["def a():\n    return 1", "def b():\n    return 2"])
        self.assertEqual((len(vectors), len(vectors[0])), (2, 64))
        self.assertTrue(any(p == "/api/embed" for p, _ in LOG))

    def test_embeddings_fall_back_to_hashing_without_a_server(self):
        emb = make_embedder(Settings(ollama_url="http://127.0.0.1:9", embeddings="auto"))
        self.assertTrue(emb.name.startswith("hash-"))


class EndToEnd(GitTestCase):
    def test_a_real_review_with_the_model_server(self):
        LOG.clear()
        self.work = self.pg_repo()
        body = ("def total(rows, tax):\n    out = 0\n    for row in rows:\n        out += row.price * row.qty\n"
                "    if out > 100:\n        out -= 10\n    return out * (1 + tax)\n")
        self.write("a.py", "import os\n\n\n" + body)
        self.write("b.py", body.replace("total", "cost").replace("tax", "vat"))
        self.pg("add", ".")
        self.pg("commit", "-m", "x")
        repo = Repository(self.work)
        store = Store("sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"))
        self.addCleanup(store.close)
        s = settings()
        embedder, llm = make_embedder(s), make_chat_model(s)
        stats = indexer.index_commit(repo, store, embedder)
        rollup = project_rollup(store, stats["repo"])
        files = store.file_map(stats["repo"])
        sources = {"a.py": self.slurp(os.path.join(self.work, "a.py")), "b.py": self.slurp(os.path.join(self.work, "b.py"))}
        agent = ReviewAgent(store, embedder, llm, read_source=sources.__getitem__)
        got = agent.review_file(stats["repo"], "a.py", files["a.py"], slice_for(rollup, "a.py"), sources["a.py"])
        self.assertEqual(got["mode"], "model:qwen2.5-coder:7b")
        self.assertIn("unused-import", {f["kind"] for f in got["findings"]})
        self.assertEqual(next(f for f in got["findings"] if f["kind"] == "unused-import")["reason"], "looks genuine")
        self.assertEqual(got["duplicates"][0]["reason"], "same rule twice")
        self.assertEqual(got["duplicates"][0]["suggestion"]["name"], "weighted_total")
        chats = [p for path, p in LOG if path == "/api/chat"]
        self.assertGreaterEqual(len(chats), 3)
        self.assertTrue(any("import os" in c["messages"][-1]["content"] for c in chats))     # the model was shown the code
        embeds = [p for path, p in LOG if path == "/api/embed"]
        self.assertTrue(embeds)


if __name__ == "__main__":
    unittest.main()
