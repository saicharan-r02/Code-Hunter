"""A task that Redis hands to a worker and then loses (the worker was killed in the moment between the two) is sent again.

These tests need no Redis: the guard is given a stand-in for "does Redis hold anything?" and for "send this task".
tests/test_celery.py runs the same thing against a real Redis and real worker processes.
"""

import os
import shutil
import sys
import tempfile
import threading
import unittest

from helpers import ROOT

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter import pipeline                                           # noqa: E402
from codehunter.settings import Settings                                  # noqa: E402


def job(run, path):
    return {"run": run, "repo_path": "/nowhere", "repo_id": "r", "path": path, "blob": "b-" + path, "project": {}, "sig": "s"}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehunter-guard-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.settings = Settings(home=os.path.join(self.tmp, "ch"), llm="offline", embeddings="hash",
                                 database_url="sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"))
        self.addCleanup(pipeline.forget_runtimes)
        self.store = pipeline.get_runtime(self.settings).store
        self.sent = []
        self.empty = True

    def start(self, files, reviewed=(), **kw):
        run = self.store.start_run("r", "c" * 40, len(files))
        for path in reviewed:
            self.store.save_review(run, path, "b-" + path, "ok", {"findings": []})
        guard = pipeline.LostTaskGuard(run, [job(run, p) for p in files], self.settings, queue="codehunter",
                                       broker_empty=lambda: self.empty, publish=lambda j: self.sent.append(j["path"]), **kw)
        return run, guard

    def test_a_file_with_no_review_is_sent_again_once_redis_holds_nothing(self):
        run, guard = self.start(["a.py", "b.py"], reviewed=["a.py"])
        self.assertTrue(guard.check())
        self.assertEqual(self.sent, [], "one quiet look is not enough")
        self.assertTrue(guard.check())
        self.assertEqual(self.sent, ["b.py"])                                 # only the file that has no review
        self.assertEqual(self.store.get_run(run)["summary"]["requeued"], 1)

    def test_nothing_is_sent_while_redis_still_holds_work(self):
        _, guard = self.start(["a.py", "b.py"])
        self.empty = False                                                    # tasks are waiting or being worked on
        for _ in range(6):
            self.assertTrue(guard.check())
        self.assertEqual(self.sent, [])

    def test_two_quiet_looks_must_follow_each_other(self):
        _, guard = self.start(["a.py"])
        for empty in (True, False, True, False, True):
            self.empty = empty
            guard.check()
        self.assertEqual(self.sent, [])

    def test_a_file_that_is_lost_again_and_again_ends_as_an_error_and_the_run_finishes(self):
        run, guard = self.start(["a.py"], max_resends=3)
        for _ in range(2 * 3):
            guard.check()
        self.assertEqual(self.sent, ["a.py"] * 3)
        self.assertEqual(self.store.get_run(run)["status"], "running")
        guard.check()
        guard.check()                                                         # the fourth time is the give-up
        row = self.store.get_run(run)
        self.assertEqual((row["status"], row["done"], row["total"]), ("done-with-errors", 1, 1))
        review = self.store.get_review(run, "a.py")
        self.assertEqual(review["status"], "error")
        self.assertIn("lost 3 times", review["data"]["error"])
        self.assertIn("hunt review --force", review["data"]["error"])
        self.assertFalse(guard.check(), "the run has ended: nothing more to watch")

    def test_a_finished_run_is_left_alone(self):
        run, guard = self.start(["a.py"], reviewed=["a.py"])
        pipeline.finalize_run(self.store, run)
        self.assertFalse(guard.check())
        self.assertEqual(self.sent, [])

    def test_when_redis_cannot_be_asked_the_guard_does_nothing(self):
        dead = Settings(redis_url="redis://127.0.0.1:9/0")
        self.assertFalse(pipeline.broker_is_empty(dead.redis_url, "codehunter"))

    def test_the_worker_says_clearly_when_redis_is_not_running(self):
        from codehunter.reviewcmds import redis_hint
        hint = redis_hint(Settings(redis_url="redis://127.0.0.1:9/0"))
        self.assertIn("Redis does not answer at redis://127.0.0.1:9/0", hint)
        self.assertIn("docker start ch-redis", hint)
        self.assertIn("docker compose start redis", hint)

    def test_the_background_thread_sends_the_file_and_stops_when_the_run_ends(self):
        run, guard = self.start(["a.py", "b.py"], reviewed=["a.py"])
        store = self.store

        def worker_that_does_its_job(j):                                      # what a Celery worker would do with the task
            self.sent.append(j["path"])
            done, total = store.save_review(run, j["path"], j["blob"], "ok", {"findings": []})
            if done >= total:
                pipeline.finalize_run(store, run)
        guard.publish = worker_that_does_its_job
        thread = pipeline.start_guard(guard, interval=0.05)
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.sent, ["b.py"])
        self.assertEqual(self.store.get_run(run)["status"], "done")
        self.assertEqual([t.name for t in threading.enumerate() if t.name.startswith("codehunter-guard")], [])

    def test_stop_guards_stops_a_guard_whose_run_never_ends(self):
        run, guard = self.start(["a.py"])
        self.empty = False
        thread = pipeline.start_guard(guard, interval=0.05)
        self.assertTrue(thread.is_alive())
        pipeline.stop_guards()
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.get_run(run)["status"], "running")


if __name__ == "__main__":
    unittest.main()
