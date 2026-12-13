"""The pipeline with the in-process (thread) executor: what gets reviewed, what is reused, and what survives a failure."""

import os
import sys
import unittest
from unittest import mock

from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter import pipeline                                           # noqa: E402
from codehunter.agent import ReviewAgent                                  # noqa: E402
from codehunter.settings import Settings                                    # noqa: E402

LIB = "def helper_public(x):\n    return x + 1\n"
MAIN = "from lib import helper_public\n\nprint(helper_public(1))\n"
SHAPE = ("def {name}(items, vat):\n    amount = 0\n    for item in items:\n        amount += item.price * item.qty\n"
         "    if amount > 100:\n        amount -= 10\n    return amount * (1 + vat)\n\n\nprint({name}([], 0.2))\n")


class PipelineBase(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.settings = Settings(home=os.path.join(self.tmp, "ch"), database_url="sqlite:///" + os.path.join(self.tmp, "h.db").replace(os.sep, "/"),
                                 llm="offline", embeddings="hash")
        self.addCleanup(pipeline.forget_runtimes)

    def commit(self, files=None, delete=(), msg="c"):
        for rel, text in (files or {}).items():
            self.write(rel, text)
        for rel in delete:
            os.remove(os.path.join(self.work, rel))
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-m", msg)

    def review(self, **kw):
        info = pipeline.start_review(self.work, settings=self.settings, executor="inline", **kw)
        row = pipeline.wait_for_run(info["run"], self.settings, timeout=60)
        return info, row

    def reviews(self, run):
        return {r["path"]: r for r in pipeline.get_runtime(self.settings).store.reviews(run)}


class WithoutTheAiPackages(PipelineBase):
    def test_review_says_what_to_install_before_doing_any_work(self):
        self.commit({"lib.py": LIB, "main.py": MAIN})
        with mock.patch.dict(sys.modules, {"langgraph.graph": None}):
            with self.assertRaises(ImportError):
                pipeline.start_review(self.work, settings=self.settings, executor="inline")
        self.assertEqual(pipeline.get_runtime(self.settings).store.runs(), [])            # nothing was started


class Incremental(PipelineBase):
    def test_first_run_reviews_every_file_and_finishes(self):
        self.commit({"lib.py": LIB, "main.py": MAIN, "a.py": SHAPE.format(name="alpha"), "b.py": SHAPE.format(name="beta")})
        info, row = self.review()
        self.assertEqual((info["files"], info["queued"], info["reused"], info["executor"]), (4, 4, 0, "inline"))
        self.assertEqual((row["status"], row["done"], row["total"]), ("done", 4, 4))
        self.assertEqual(row["summary"]["by_kind"]["duplicate"], 1)
        self.assertEqual(row["summary"]["errors"], 0)
        self.assertEqual(set(self.reviews(info["run"])), {"lib.py", "main.py", "a.py", "b.py"})

    def test_a_run_with_nothing_new_queues_nothing(self):
        self.commit({"lib.py": LIB, "main.py": MAIN})
        self.review()
        info, row = self.review()
        self.assertEqual((info["queued"], info["reused"], info["executor"]), (0, 2, "none"))
        self.assertEqual(row["status"], "done")
        self.assertTrue(all(r["data"].get("reused") for r in self.reviews(info["run"]).values()))

    def test_only_the_changed_file_is_reviewed_again(self):
        self.commit({"lib.py": LIB, "main.py": MAIN, "a.py": SHAPE.format(name="alpha"), "z.py": "def zed():\n    return 1\n\n\nprint(zed())\n"})
        self.review()
        self.commit({"z.py": "def zed():\n    return 2\n\n\nprint(zed())\n"}, msg="edit z")
        info, row = self.review()
        self.assertEqual((info["queued"], info["reused"]), (1, 3))
        self.assertEqual([p for p, r in self.reviews(info["run"]).items() if not r["data"].get("reused")], ["z.py"])
        self.assertEqual(info["index"]["modified"], 1)

    def test_a_file_is_reviewed_again_when_a_change_elsewhere_changes_what_is_said_about_it(self):
        self.commit({"lib.py": LIB, "main.py": MAIN})
        first, _ = self.review()
        self.assertFalse([f for f in self.reviews(first["run"])["lib.py"]["data"]["findings"] if f["kind"] == "dead-function"])
        self.commit({"main.py": "print('no more calls')\n"}, msg="drop the call")
        info, _ = self.review()
        self.assertEqual(info["index"]["unchanged"], 1)                    # lib.py itself did not change ...
        self.assertEqual(info["queued"], 2)                                # ... but it is reviewed again
        names = [f["name"] for f in self.reviews(info["run"])["lib.py"]["data"]["findings"] if f["kind"] == "dead-function"]
        self.assertEqual(names, ["helper_public"])

    def test_force_reviews_everything(self):
        self.commit({"lib.py": LIB, "main.py": MAIN})
        self.review()
        info, _ = self.review(force=True)
        self.assertEqual((info["queued"], info["reused"]), (2, 0))

    def test_removing_a_file_removes_it_from_the_next_run(self):
        self.commit({"lib.py": LIB, "main.py": MAIN, "gone.py": SHAPE.format(name="gone")})
        self.review()
        self.commit(delete=["gone.py"], msg="rm")
        info, row = self.review()
        self.assertEqual(set(self.reviews(info["run"])), {"lib.py", "main.py"})
        self.assertEqual(row["total"], 2)


class Failures(PipelineBase):
    def test_one_file_failing_does_not_stop_the_run(self):
        self.commit({"lib.py": LIB, "main.py": MAIN, "a.py": SHAPE.format(name="alpha")})
        real = ReviewAgent.review_file

        def flaky(self, repo, path, blob, project, source=None):
            if path == "a.py":
                raise RuntimeError("the model exploded")
            return real(self, repo, path, blob, project, source)
        with mock.patch.object(ReviewAgent, "review_file", flaky):
            info, row = self.review()
        self.assertEqual(row["status"], "done-with-errors")
        self.assertEqual((row["done"], row["total"], row["summary"]["errors"]), (3, 3, 1))
        bad = self.reviews(info["run"])["a.py"]
        self.assertEqual(bad["status"], "error")
        self.assertIn("the model exploded", bad["data"]["error"])
        self.assertEqual(self.reviews(info["run"])["lib.py"]["status"], "ok")

    def test_a_failed_file_is_tried_again_next_time_not_reused(self):
        self.commit({"a.py": SHAPE.format(name="alpha")})
        with mock.patch.object(ReviewAgent, "review_file", side_effect=RuntimeError("x")):
            self.review()
        info, row = self.review()
        self.assertEqual((info["queued"], info["reused"]), (1, 0))
        self.assertEqual(row["status"], "done")

    def test_empty_repository_of_no_code_finishes_immediately(self):
        self.commit({"README.md": "hello\n"})
        info, row = self.review()
        self.assertEqual((info["files"], row["status"]), (0, "done"))

    def test_executor_choice_falls_back_to_threads_when_there_is_no_worker(self):
        s = Settings(redis_url="redis://127.0.0.1:9/0")
        mode, why = pipeline.choose_executor("auto", s)
        self.assertEqual(mode, "inline")
        self.assertIn("no Redis", why)
        self.assertEqual(pipeline.choose_executor("inline", s)[0], "inline")


if __name__ == "__main__":
    unittest.main()
