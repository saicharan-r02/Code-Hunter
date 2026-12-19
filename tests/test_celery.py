"""Real Redis, real Celery worker processes, real database: reviews run in parallel and survive a killed worker.

Skipped when redis-server or celery is not installed. The language model is a stand-in HTTP server that takes a
fixed time per answer, so the speed-up from several workers can be measured without a real model.
"""

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import ROOT, GitTestCase, pgvector_problem

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fake_ollama                                                       # noqa: E402

HAVE = bool(shutil.which("redis-server"))
try:
    import celery                                                        # noqa: F401
    import redis                                                         # noqa: F401
except ImportError:
    HAVE = False

try:
    import pixeltable_pgserver
    import psycopg                                                       # noqa: F401
    HAVE_PG = True
except ImportError:
    HAVE_PG = False

STATE = {}
FILES = 12
DELAY = 0.5


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def setUpModule():
    if not HAVE:
        return
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(var, None)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    port = free_port()
    STATE["dir"] = tempfile.mkdtemp(prefix="redis-")
    STATE["redis"] = subprocess.Popen(["redis-server", "--port", str(port), "--save", "", "--appendonly", "no", "--dir", STATE["dir"],
                                       "--bind", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import redis as r
    for _ in range(50):
        try:
            if r.Redis(port=port).ping():
                break
        except Exception:
            time.sleep(0.1)
    STATE["redis_url"] = f"redis://127.0.0.1:{port}/0"
    os.environ["CODEHUNTER_REDIS_URL"] = STATE["redis_url"]
    os.environ["CODEHUNTER_VISIBILITY_TIMEOUT"] = "4"                     # production default: 900 s
    os.environ["CODEHUNTER_RESTORE_INTERVAL"] = "2"                       # production default: 30 s
    os.environ["CODEHUNTER_LOST_CHECK_SECONDS"] = "1"                     # production default: 10 s
    server, url, calls = fake_ollama.start(delay=DELAY)
    STATE.update(ollama=server, ollama_url=url, calls=calls)
    if HAVE_PG:
        STATE["pgdir"] = tempfile.mkdtemp(prefix="pgdata-")
        STATE["pg"] = pixeltable_pgserver.get_server(STATE["pgdir"], cleanup_mode="stop")


def tearDownModule():
    if STATE.get("ollama"):
        STATE["ollama"].shutdown()
    if STATE.get("redis"):
        STATE["redis"].terminate()
        STATE["redis"].wait(10)
    if STATE.get("pg"):
        STATE["pg"].cleanup()
    shutil.rmtree(STATE.get("dir", ""), ignore_errors=True)


FILE = ("import os\n\n\ndef total_{n}(rows, tax):\n    out = {n}\n    for row in rows:\n        out += row.price * row.qty\n"
        "    if out > 100:\n        out -= 10\n    return out * (1 + tax)\n\n\nprint(total_{n}([], 0.2))\n")


@unittest.skipUnless(HAVE, "needs redis-server and celery (pip install 'celery[redis]')")
class RealWorkers(GitTestCase):
    database = "sqlite"

    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        for n in range(FILES):
            self.write(f"m{n}.py", FILE.format(n=n))
        self.pg("add", ".")
        self.pg("commit", "-m", "twelve files")
        self.workers = []
        self.addCleanup(self.stop_workers)
        from codehunter import pipeline
        from codehunter.settings import Settings
        self.pipeline = pipeline
        self.addCleanup(pipeline.forget_runtimes)
        self.db_url = self.make_db()
        self.env_for_workers = {**os.environ, "PYTHONPATH": ROOT, "C_FORCE_ROOT": "1", "CODEHUNTER_DATABASE_URL": self.db_url,
                                "CODEHUNTER_OLLAMA_URL": STATE["ollama_url"], "CODEHUNTER_LLM": "auto", "CODEHUNTER_EMBEDDINGS": "hash",
                                "CODEHUNTER_HOME": os.path.join(self.tmp, "ch"), "CODEHUNTER_REDIS_URL": STATE["redis_url"]}
        self.settings = Settings(database_url=self.db_url, redis_url=STATE["redis_url"], ollama_url=STATE["ollama_url"], llm="auto",
                                 embeddings="hash", home=os.path.join(self.tmp, "ch"))
        import redis as r
        r.Redis.from_url(STATE["redis_url"]).flushall()

    def make_db(self):
        return "sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/")

    def start_worker(self, concurrency, name):
        log = open(os.path.join(self.tmp, f"{name}.log"), "w")
        proc = subprocess.Popen([sys.executable, "-m", "celery", "-A", "codehunter.celery_app", "worker", "-Q", "codehunter", "-c", str(concurrency),
                                 "--pool", "prefork", "-n", f"{name}@%h", "--loglevel", "warning"],
                                env=self.env_for_workers, stdout=log, stderr=log, start_new_session=True, cwd=self.tmp)
        self.workers.append((proc, log, name))
        return proc

    def stop_workers(self):
        for proc, log, name in self.workers:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(15)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
            log.close()

    def worker_log(self):
        out = []
        for _, _, name in self.workers:
            with open(os.path.join(self.tmp, f"{name}.log")) as f:
                out.append(f"--- {name}\n" + f.read()[-1500:])
        return "\n".join(out)

    def wait_for_workers(self, count):
        from codehunter import celery_app
        celery_app.app.conf.broker_url = STATE["redis_url"]
        deadline = time.time() + 40
        while time.time() < deadline:
            if len(self.pipeline.workers_online(timeout=1.0)) >= count:
                return
        self.fail("workers did not start:\n" + self.worker_log())

    def questions_asked(self):
        return sum(1 for path, _ in STATE["calls"] if path == "/api/chat")

    def run_review(self, force=True, timeout=90):
        started = time.time()
        info = self.pipeline.start_review(self.work, settings=self.settings, executor="celery", force=force)
        row = self.pipeline.wait_for_run(info["run"], self.settings, timeout=timeout)
        return info, row, time.time() - started

    # ------------------------------------------------------------------
    def test_files_are_reviewed_by_separate_worker_processes(self):
        self.start_worker(3, "w1")
        self.wait_for_workers(1)
        info, row, _ = self.run_review()
        self.assertEqual(info["executor"], "celery", info)
        self.assertEqual((row["status"], row["done"], row["total"]), ("done", FILES, FILES), self.worker_log())
        reviews = self.pipeline.get_runtime(self.settings).store.reviews(info["run"])
        self.assertEqual(len(reviews), FILES)
        self.assertTrue(all(r["status"] == "ok" and r["data"]["mode"].startswith("model:") for r in reviews))
        self.assertTrue(all(any(f["kind"] == "unused-import" for f in r["data"]["findings"]) for r in reviews))
        chats = [p for path, p in STATE["calls"] if path == "/api/chat"]
        self.assertGreaterEqual(len(chats), FILES)                          # every file reached the (stand-in) model
        self.assertEqual(row["summary"]["executor"], "celery")

    def test_more_workers_finish_sooner(self):
        self.start_worker(1, "solo")
        self.wait_for_workers(1)
        _, row1, slow = self.run_review()
        self.assertEqual(row1["status"], "done", self.worker_log())
        self.stop_workers()
        self.workers.clear()
        self.start_worker(4, "quad")
        self.wait_for_workers(1)
        _, row4, fast = self.run_review()
        self.assertEqual(row4["status"], "done", self.worker_log())
        print(f"\n    {FILES} files, {DELAY}s per model answer: 1 worker {slow:.1f}s, 4 workers {fast:.1f}s ({slow / fast:.1f}x)")
        self.assertLess(fast, slow * 0.6, f"1 worker {slow:.1f}s vs 4 workers {fast:.1f}s")

    def test_a_worker_killed_mid_run_loses_nothing(self):
        proc = self.start_worker(1, "doomed")
        self.wait_for_workers(1)
        info = self.pipeline.start_review(self.work, settings=self.settings, executor="celery", force=True)
        store = self.pipeline.get_runtime(self.settings).store
        deadline = time.time() + 30
        while time.time() < deadline and store.get_run(info["run"])["done"] < 3:
            time.sleep(0.05)
        # Three files are done, so the worker is between two files. Wait for its next question to the model: from then on it is
        # in the middle of a file for at least half a second. (The moment between two files is different: see the next test.)
        asked = self.questions_asked()
        while time.time() < deadline and self.questions_asked() <= asked:
            time.sleep(0.005)
        os.killpg(proc.pid, signal.SIGKILL)                                  # no warning, no clean shutdown
        proc.wait(10)
        done_when_killed = store.get_run(info["run"])["done"]
        self.assertLess(done_when_killed, FILES)
        self.start_worker(2, "rescuer")
        try:
            row = self.pipeline.wait_for_run(info["run"], self.settings, timeout=60)
        except TimeoutError as exc:
            import redis as r
            client = r.Redis.from_url(STATE["redis_url"])
            self.fail(f"{exc}\nredis keys: {[k.decode() for k in client.keys('*')]}\nunacked: {client.hkeys('unacked')}\n"
                      f"queue length: {client.llen('codehunter')}\n{self.worker_log()}")
        self.assertEqual((row["status"], row["done"], row["total"]), ("done", FILES, FILES), self.worker_log())
        self.assertEqual(len(store.reviews(info["run"])), FILES)

    def test_a_task_that_redis_loses_is_sent_again(self):
        """Redis gives a task to a worker one moment before the worker writes it down. A worker killed in that moment takes the
        task with it (this once left a run at 11 of 12 files on GitHub). Here the same thing is made to happen on purpose:
        one task is taken out of the queue before any worker is running. The run must still finish, with all 12 files."""
        import redis as r
        client = r.Redis.from_url(STATE["redis_url"])
        info = self.pipeline.start_review(self.work, settings=self.settings, executor="celery", force=True)
        self.assertEqual(client.llen("codehunter"), FILES)
        self.assertFalse(self.pipeline.broker_is_empty(STATE["redis_url"], "codehunter"))        # twelve tasks are waiting
        self.assertIsNotNone(client.rpop("codehunter"))                                          # ... and now only eleven
        self.start_worker(2, "w1")
        self.wait_for_workers(1)
        store = self.pipeline.get_runtime(self.settings).store
        row = self.pipeline.wait_for_run(info["run"], self.settings, timeout=60)
        self.assertEqual((row["status"], row["done"], row["total"]), ("done", FILES, FILES), self.worker_log())
        self.assertGreaterEqual(row["summary"]["requeued"], 1)
        self.assertEqual(len(store.reviews(info["run"])), FILES)
        self.assertTrue(all(rev["status"] == "ok" for rev in store.reviews(info["run"])))
        self.assertTrue(self.pipeline.broker_is_empty(STATE["redis_url"], "codehunter"))          # nothing is left behind

    def test_with_no_worker_running_auto_falls_back_to_threads_and_still_finishes(self):
        info = self.pipeline.start_review(self.work, settings=self.settings, executor="auto", force=True)
        self.assertEqual(info["executor"], "inline")
        self.assertIn("no Celery worker", info["why"])
        row = self.pipeline.wait_for_run(info["run"], self.settings, timeout=90)
        self.assertEqual(row["status"], "done")


@unittest.skipUnless(HAVE and HAVE_PG, "needs redis-server, celery and the pgvector test server")
class RealWorkersOnPostgres(RealWorkers):
    """The same, with PostgreSQL + pgvector shared by the submitter and every worker process."""

    def make_db(self):
        import psycopg
        uri = STATE["pg"].get_uri()
        if "problem" not in STATE:
            STATE["problem"] = pgvector_problem(uri)
        if STATE["problem"]:
            self.skipTest(STATE["problem"])
        with psycopg.connect(uri, autocommit=True) as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        return uri

    test_more_workers_finish_sooner = None                                    # timing is measured once, on SQLite
    test_with_no_worker_running_auto_falls_back_to_threads_and_still_finishes = None


if __name__ == "__main__":
    unittest.main()
