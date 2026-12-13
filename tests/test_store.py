"""CodeHunter's memory and incremental indexing, run against SQLite and against real PostgreSQL + pgvector.

The repositories are built with codehunter itself (`hunt add`, `hunt commit`), so these tests also prove the
indexer reads what codehunter writes. The key promise is checked with a counter on the embedder: after a one-file
change, exactly that file's pieces are embedded again and nothing else.
"""

import os
import sys
import tempfile
import unittest

from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter.repo import Repository                                  # noqa: E402
from codehunter import indexer                                   # noqa: E402
from codehunter.chunks import chunk_file                         # noqa: E402
from codehunter.embeddings import HashingEmbedder                # noqa: E402
from codehunter.store import Store                               # noqa: E402

try:
    import psycopg                                               # noqa: F401
    import pixeltable_pgserver
    HAVE_PG = True
except ImportError:                                              # pragma: no cover
    HAVE_PG = False

_PG = {}


def setUpModule():
    if HAVE_PG:
        _PG["dir"] = tempfile.mkdtemp(prefix="pgdata-")
        _PG["server"] = pixeltable_pgserver.get_server(_PG["dir"], cleanup_mode="stop")
        import psycopg as pg
        with pg.connect(_PG["server"].get_uri(), autocommit=True) as c:
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")


def tearDownModule():
    if _PG.get("server"):
        _PG["server"].cleanup()


class CountingEmbedder(HashingEmbedder):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def embed_documents(self, texts):
        self.calls += len(texts)
        return super().embed_documents(texts)


def func(name, body_marker, extra=""):
    """A 6-line function whose body depends on body_marker, so different markers do not look alike."""
    return (f"def {name}(items, limit):\n"
            f"    total = 0\n"
            f"    for item in items:\n"
            f"        total += item * {body_marker}\n"
            f"        {extra or 'pass'}\n"
            f"    return total if total < limit else limit\n")


class Memory:
    """Every test here runs once per database (see the two subclasses below)."""

    def make_store(self):
        raise NotImplementedError

    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.repo = Repository(self.work)
        self.store = self.make_store()
        self.addCleanup(self.store.close)
        self.emb = CountingEmbedder()

    def commit(self, files=None, delete=(), msg="change"):
        for rel, content in (files or {}).items():
            self.write(rel, content)
        for rel in delete:
            os.remove(os.path.join(self.work, rel))
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-m", msg)

    def index(self):
        return indexer.index_commit(self.repo, self.store, self.emb)

    def base(self):
        self.commit({"a.py": func("alpha", 2), "b.py": func("beta", 3, "total += 1"),
                     "c.py": func("gamma", 5) + "\n\n" + func("delta", 7),
                     "README.md": "# not code\n", "pkg/util.js": "function f(a) {\n  return a + 1;\n}\nfunction g(a) {\n  return a * 2;\n}\n"})

    # ------------------------------------------------------------ the main promise
    def test_first_index_covers_every_code_file(self):
        self.base()
        stats = self.index()
        self.assertEqual(stats["added"], 4)                      # a, b, c, util.js (README is not code)
        self.assertEqual(stats["unchanged"], 0)
        self.assertGreater(stats["embedded_chunks"], 0)
        self.assertEqual(self.emb.calls, stats["embedded_chunks"])
        self.assertEqual(set(self.store.file_map(stats["repo"])), {"a.py", "b.py", "c.py", "pkg/util.js"})

    def test_unchanged_repository_does_no_work_at_all(self):
        self.base()
        self.index()
        before = self.emb.calls
        stats = self.index()
        self.assertEqual((stats["added"], stats["modified"], stats["removed"]), (0, 0, 0))
        self.assertEqual(stats["unchanged"], 4)
        self.assertEqual((stats["analysed"], stats["embedded_chunks"]), (0, 0))
        self.assertEqual(self.emb.calls, before)

    def test_only_the_changed_file_is_reindexed(self):
        self.base()
        first = self.index()
        before = self.emb.calls
        self.commit({"b.py": func("beta", 3, "total += 99") + "\n\n" + func("beta_two", 11)}, msg="edit b")
        stats = self.index()
        self.assertEqual((stats["modified"], stats["unchanged"], stats["added"]), (1, 3, 0))
        self.assertEqual(stats["plan"].changed, ["b.py"])
        expected = len(chunk_file("b.py", self.slurp(os.path.join(self.work, "b.py"))))
        self.assertEqual(stats["embedded_chunks"], expected)
        self.assertEqual(self.emb.calls - before, expected)
        self.assertEqual(stats["analysed"], 1)
        self.assertEqual(stats["repo"], first["repo"])

    def test_removed_file_is_forgotten_and_its_memory_collected(self):
        self.base()
        stats = self.index()
        chunks_before = self.store.counts(stats["repo"])["chunks"]
        self.commit(delete=["c.py"], msg="remove c")
        stats = self.index()
        self.assertEqual(stats["removed"], 1)
        self.assertNotIn("c.py", self.store.file_map(stats["repo"]))
        self.assertEqual(stats["forgotten"], 1)
        self.assertLess(self.store.counts(stats["repo"])["chunks"], chunks_before)
        self.assertEqual(stats["embedded_chunks"], 0)

    def test_rename_costs_nothing(self):
        self.base()
        self.index()
        before = self.emb.calls
        os.makedirs(os.path.join(self.work, "lib"), exist_ok=True)
        os.replace(os.path.join(self.work, "a.py"), os.path.join(self.work, "lib", "alpha.py"))
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-am", "move a")
        stats = self.index()
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual((stats["added"], stats["removed"]), (0, 0))
        self.assertEqual(self.emb.calls, before)
        self.assertEqual(stats["plan"].changed, [])
        self.assertIn("lib/alpha.py", self.store.file_map(stats["repo"]))
        self.assertNotIn("a.py", self.store.file_map(stats["repo"]))

    def test_identical_contents_in_two_paths_are_embedded_once(self):
        self.commit({"one.py": func("same", 4), "two.py": func("same", 4)})
        stats = self.index()
        self.assertEqual(stats["added"], 2)
        self.assertEqual(stats["embedded_chunks"], len(chunk_file("one.py", func("same", 4))))
        self.assertEqual(self.store.counts()["blobs"], 1)

    def test_changed_embedder_forces_a_full_reembed(self):
        self.base()
        self.index()
        other = CountingEmbedder()
        other.dim, other.name = 128, "hash-128"
        stats = indexer.index_commit(self.repo, self.store, other)
        self.assertTrue(stats["embedder_reset"])
        self.assertGreater(other.calls, 0)
        self.assertEqual(stats["embedded_chunks"], other.calls)

    def test_stale_analysis_version_reanalyses_without_reembedding(self):
        self.base()
        stats = self.index()
        blob = self.store.file_map(stats["repo"])["a.py"]
        self.store.put_facts(blob, {"v": 0}, 0)                  # pretend the analysis rules were older when this ran
        before = self.emb.calls
        stats = self.index()
        self.assertEqual((stats["unchanged"], stats["repaired"]), (4, 1))
        self.assertEqual((stats["analysed"], stats["embedded_chunks"]), (1, 0))
        self.assertEqual(self.emb.calls, before)
        self.assertEqual(self.store.get_facts(blob)["defs"][0]["name"], "alpha")

    def test_a_run_that_died_half_way_is_repaired_next_time(self):
        self.base()
        stats = self.index()
        blob = self.store.file_map(stats["repo"])["b.py"]
        for table in ("chunks", "facts", "blobs"):               # as if the process was killed before it stored b.py
            self.store.db.run(f"DELETE FROM {table} WHERE blob=?", (blob,))
        stats = self.index()
        self.assertEqual(stats["repaired"], 1)
        self.assertGreater(stats["embedded_chunks"], 0)
        self.assertIsNotNone(self.store.get_facts(blob))

    # ------------------------------------------------------------ similarity search (the RAG part)
    def test_similar_code_elsewhere_is_found_even_with_renamed_variables(self):
        original = ("def total_price(lines, tax):\n    subtotal = 0\n    for line in lines:\n        subtotal += line.price * line.qty\n"
                    "    if subtotal > 100:\n        subtotal -= 10\n    return subtotal * (1 + tax)\n")
        renamed = original.replace("total_price", "cart_cost").replace("subtotal", "running").replace("lines", "rows").replace("line", "row")
        unrelated = ("def parse_header(raw):\n    parts = raw.split(':', 1)\n    if len(parts) != 2:\n        raise ValueError(raw)\n"
                     "    name, value = parts\n    return name.strip().lower(), value.strip()\n")
        self.commit({"billing.py": original, "shop/cart.py": renamed, "http.py": unrelated})
        stats = self.index()
        found = self.store.neighbours(stats["repo"], "billing.py", k=3, min_sim=0.85)
        others = {n["other"]["path"] for n in found}
        self.assertIn("shop/cart.py", others)
        self.assertNotIn("http.py", others)
        self.assertNotIn("billing.py", others)                  # never reports a file as similar to itself
        best = max(found, key=lambda n: n["similarity"])
        self.assertGreater(best["similarity"], 0.9)
        self.assertEqual(best["chunk"]["name"], "total_price")

    def test_no_neighbours_when_nothing_is_alike(self):
        self.commit({"a.py": func("alpha", 2),
                     "b.py": "class Config:\n    def __init__(self, path):\n        self.path = path\n        self.data = {}\n"
                             "    def load(self):\n        with open(self.path) as f:\n            self.data = dict(line.split('=') for line in f)\n"})
        stats = self.index()
        self.assertEqual(self.store.neighbours(stats["repo"], "a.py", k=3, min_sim=0.95), [])

    def test_search_is_limited_to_one_repository(self):
        self.commit({"a.py": func("alpha", 2)})
        mine = self.index()
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.pg("init", cwd=other)
        self.write("z.py", func("alpha", 2), cwd=other)
        self.pg("add", ".", cwd=other)
        self.tick()
        self.pg("commit", "-m", "x", cwd=other)
        theirs = indexer.index_commit(Repository(other), self.store, self.emb)
        self.assertNotEqual(mine["repo"], theirs["repo"])
        self.assertEqual(self.store.neighbours(mine["repo"], "a.py", min_sim=0.5), [])

    # ------------------------------------------------------------ runs and reviews
    def test_review_counter_has_exactly_one_last_finisher(self):
        run = self.store.start_run("r", "c" * 40, 3)
        seen = [self.store.save_review(run, f"f{i}.py", "b", "ok", {"i": i}) for i in range(3)]
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])
        self.assertEqual(self.store.save_review(run, "f1.py", "b", "ok", {"again": True}), (3, 3))   # retry: not double counted
        self.assertEqual(len(self.store.reviews(run)), 3)
        self.store.finish_run(run, "done", {"x": 1})
        self.assertEqual(self.store.get_run(run)["status"], "done")
        self.assertEqual(self.store.get_run(run)["summary"], {"x": 1})

    def test_forget_repo_removes_one_repository_and_only_what_it_alone_used(self):
        self.commit({"a.py": func("alpha", 2)})
        mine = self.index()
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.pg("init", cwd=other)
        self.write("z.py", func("zeta", 9), cwd=other)
        self.pg("add", ".", cwd=other)
        self.tick()
        self.pg("commit", "-m", "x", cwd=other)
        theirs = indexer.index_commit(Repository(other), self.store, self.emb)
        run = self.store.start_run(mine["repo"], mine["commit"], 1)
        self.store.save_review(run, "a.py", "b", "ok", {})
        self.store.forget_repo(mine["repo"])
        self.assertEqual(self.store.file_map(mine["repo"]), {})
        self.assertEqual(self.store.runs(mine["repo"]), [])
        self.assertEqual(self.store.reviews(run), [])
        self.assertEqual([r["id"] for r in self.store.repos()], [theirs["repo"]])
        self.assertEqual(set(self.store.file_map(theirs["repo"])), {"z.py"})            # the other repository is untouched
        self.assertEqual(self.store.counts()["blobs"], 1)                                # only its blob is left
        self.store.forget_repo(mine["repo"])                                             # forgetting twice is harmless

    def test_exactly_one_finisher_even_when_many_files_finish_at_the_same_moment(self):
        """Fast reviews (the offline reviewer) end together. If two of them counted before either committed, nobody would
        see done == total and the run would hang forever one file short. Run it many times: it is a race."""
        import threading
        for trial in range(12):
            total = 6
            run = self.store.start_run("r", "c" * 40, total)
            gate = threading.Barrier(total)
            finishers, errors = [], []

            def finish(i):
                try:
                    gate.wait(10)
                    done, of = self.store.save_review(run, f"f{i}.py", "b", "ok", {"i": i})
                    if done >= of:
                        finishers.append(i)
                except Exception as exc:                          # pragma: no cover - reported below
                    errors.append(repr(exc))
            threads = [threading.Thread(target=finish, args=(i,)) for i in range(total)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(errors, [], f"trial {trial}")
            self.assertEqual(len(finishers), 1, f"trial {trial}: {len(finishers)} threads saw the run complete (should be exactly 1)")
            self.assertEqual(self.store.get_run(run)["done"], total)

    def test_facts_for_returns_cached_facts_of_current_files(self):
        self.base()
        stats = self.index()
        facts = self.store.facts_for(stats["repo"])
        self.assertEqual(set(facts), {"a.py", "b.py", "c.py", "pkg/util.js"})
        self.assertEqual(facts["a.py"]["defs"][0]["name"], "alpha")


class SqliteMemory(Memory, GitTestCase):
    def make_store(self):
        return Store("sqlite:///" + os.path.join(self.tmp, "memory.db").replace(os.sep, "/"))


@unittest.skipUnless(HAVE_PG, "needs psycopg and pixeltable_pgserver (pip install 'psycopg[binary]' pixeltable-pgserver)")
class PostgresMemory(Memory, GitTestCase):
    def make_store(self):
        import psycopg as pg
        uri = _PG["server"].get_uri()
        with pg.connect(uri, autocommit=True) as c:             # a clean database for every test
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        return Store(uri)

    def test_vectors_really_live_in_a_pgvector_column(self):
        self.base()
        self.index()
        row = self.store.db.one("SELECT format_type(a.atttypid, a.atttypmod) AS t FROM pg_attribute a "
                                "WHERE a.attrelid='chunks'::regclass AND a.attname='embedding'")
        self.assertEqual(row["t"], f"vector({self.emb.dim})")
        row = self.store.db.one("SELECT 1 - (embedding <=> embedding) AS self_sim FROM chunks LIMIT 1")
        self.assertAlmostEqual(float(row["self_sim"]), 1.0, places=5)


if __name__ == "__main__":
    unittest.main()
