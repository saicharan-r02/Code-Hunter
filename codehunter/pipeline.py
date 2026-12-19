"""From "a commit arrived" to "every changed file has been reviewed".

    1. index      only files whose blob id changed are analysed and embedded            (indexer.py)
    2. roll up    dead functions and duplicate groups across the whole project, from cached facts (rollup.py)
    3. fan out    one review task per file that needs one, onto a Redis queue for Celery workers, or onto a
                  thread pool when no worker is running
    4. collect    each task stores its review; whichever finishes last closes the run

A file needs a review when its contents changed, or when what the project-wide pass says about it changed
(for example the only caller of one of its functions was just deleted). Everything else is reused from the
previous run, so a push that touches three files costs three reviews however big the repository is.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import analysis, indexer
from .agent import ReviewAgent, summarize
from .settings import Settings
from .embeddings import make_embedder
from .llm import make_chat_model
from .rollup import project_rollup, slice_for
from .store import Store

_lock = threading.Lock()
_runtimes: dict = {}
_pool: dict = {}


@dataclass
class Runtime:
    settings: Settings
    store: Store
    embedder: object
    llm: object


def get_runtime(settings: Settings | None = None) -> Runtime:
    """One store/embedder/model per process (the store keeps one connection per thread)."""
    s = settings or Settings.from_env()
    key = (s.db_url, s.ollama_url, s.chat_model, s.embed_model, s.llm, s.embeddings, s.allow_remote)
    with _lock:
        rt = _runtimes.get(key)
        if rt is None:
            rt = _runtimes[key] = Runtime(s, Store(s.db_url), make_embedder(s), make_chat_model(s))
        return rt


def forget_runtimes() -> None:
    stop_guards()
    with _lock:
        for rt in _runtimes.values():
            rt.store.close()
        _runtimes.clear()


def slice_signature(project: dict) -> str:
    """A fingerprint of what the project-wide pass says about one file (so a changed verdict triggers a re-review)."""
    dead = sorted((d["kind"], d["name"], d["line"], d["confidence"]) for d in project["dead"])
    clones = sorted(c["id"] for c in project["clones"])
    return hashlib.sha1(json.dumps([dead, clones]).encode()).hexdigest()[:16]


def finalize_run(store: Store, run: str) -> dict:
    reviews = store.reviews(run)
    ok = [r["data"] for r in reviews if r["status"] == "ok"]
    errors = [r for r in reviews if r["status"] == "error"]
    summary = summarize(ok)
    summary["errors"] = len(errors)
    summary["seconds"] = round(sum(r["seconds"] for r in reviews), 2)
    store.update_run_summary(run, summary)
    store.finish_run(run, "done-with-errors" if errors else "done", store.get_run(run)["summary"])
    return summary


def _reader(repo, store, repo_id):
    files: dict = {}

    def read(path: str) -> str:
        if not files:
            files.update(store.file_map(repo_id))
        blob = files.get(path)
        return analysis.decode_source(repo.objects.read(blob)[1]) if blob else ""
    return read


def error_result(path: str, blob: str, message: str) -> dict:
    """What is stored for a file that could not be reviewed (the run still finishes, with this one marked as an error)."""
    return {"path": path, "blob": blob, "mode": "error", "error": message[:500], "findings": [], "duplicates": [], "similar": [],
            "notes": [], "counts": {"confirmed": 0, "unverified": 0, "dismissed": 0}}


def review_task(run: str, repo_path: str, repo_id: str, path: str, blob: str, project: dict, sig: str, settings: Settings | None = None) -> dict:
    """Review ONE file. Runs inside a Celery worker or a thread; never raises (a failure is recorded as the file's review)."""
    from .repo import Repository
    started = time.time()
    rt = get_runtime(settings)
    try:
        repo = Repository(repo_path)
        read = _reader(repo, rt.store, repo_id)
        agent = ReviewAgent(rt.store, rt.embedder, rt.llm, read_source=read, similarity=rt.settings.similarity)
        result = agent.review_file(repo_id, path, blob, project, source=read(path))
        result["sig"] = sig
        status = "ok"
    except Exception as exc:                                     # one bad file must not stop the run
        result = error_result(path, blob, f"{type(exc).__name__}: {exc}")
        status = "error"
    done, total = rt.store.save_review(run, path, blob, status, result, time.time() - started)
    if done >= total:
        finalize_run(rt.store, run)
    return {"path": path, "status": status, "done": done, "total": total}


# ------------------------------------------------------------------ choosing how to run tasks
def broker_up(redis_url: str, timeout: float = 1.0) -> bool:
    try:
        import redis
        return bool(redis.Redis.from_url(redis_url, socket_connect_timeout=timeout, socket_timeout=timeout).ping())
    except Exception:
        return False


def workers_online(timeout: float = 1.5) -> list[str]:
    try:
        from .celery_app import app
        reply = app.control.inspect(timeout=timeout).ping() or {}
        return sorted(reply)
    except Exception:
        return []


# ------------------------------------------------------------------ a task that Redis handed over and then lost
MAX_RESENDS = 3


def broker_is_empty(redis_url: str, queue: str) -> bool:
    """True only when Redis shows no waiting task and no task being worked on for this queue.

    ``False`` also means "could not find out": the guard below then does nothing, which is the safe answer."""
    try:
        import redis
        client = redis.Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=5)
        for key in client.scan_iter(match=queue + "*", count=200):         # the list(s) of waiting tasks
            if client.type(key) == b"list" and client.llen(key):
                return False
        for raw in client.hvals("unacked"):                                # tasks a worker has taken and not finished
            if json.loads(raw)[-1] == queue:
                return False
        return True
    except Exception:
        return False


class LostTaskGuard:
    """Watches one run that was sent to Celery workers, and sends a file again if its task has vanished.

    Redis gives a task to a worker one moment *before* the worker writes it into its "unacked" list. A worker killed in that
    moment takes the task with it, and the run would wait for ever for its last file. So: when Redis holds nothing for this
    queue (nothing waiting, nothing being worked on) in two looks in a row, and the run still has files without a review,
    those files are sent again (reviews are idempotent, so a double run is harmless). A file is sent at most ``max_resends``
    times; after that it is stored as an error, so the run always ends."""

    def __init__(self, run: str, jobs: list[dict], settings: Settings, *, queue: str, max_resends: int = MAX_RESENDS,
                 broker_empty=None, publish=None):
        self.run, self.jobs, self.max_resends = run, list(jobs), max_resends
        self.rt = get_runtime(settings)
        self.broker_empty = broker_empty or (lambda: broker_is_empty(settings.redis_url, queue))
        self.publish = publish or self._publish
        self.queue, self.quiet, self.sent = queue, 0, {}

    def _publish(self, job: dict) -> None:
        from .tasks import review_file_task
        review_file_task.apply_async(kwargs=job, queue=self.queue)

    def check(self) -> bool:
        """Look once. Returns False when there is nothing more to watch (the run has ended)."""
        store = self.rt.store
        row = store.get_run(self.run)
        if row is None or row["status"] != "running":
            return False
        self.quiet = self.quiet + 1 if self.broker_empty() else 0
        if self.quiet < 2:
            return True
        self.quiet = 0
        have = store.review_paths(self.run)
        resent = 0
        for job in self.jobs:
            if job["path"] in have:
                continue
            tries = self.sent.get(job["path"], 0)
            if tries < self.max_resends:
                self.publish(job)
                self.sent[job["path"]] = tries + 1
                resent += 1
                continue
            message = f"the review task was lost {tries} times in the queue and sent again each time; run `hunt review --force` to try again"
            done, total = store.save_review(self.run, job["path"], job["blob"], "error", error_result(job["path"], job["blob"], message))
            if done >= total:
                finalize_run(store, self.run)
        if resent:
            store.update_run_summary(self.run, {"requeued": sum(self.sent.values())})
        return True


_guards: dict = {}


def start_guard(guard: LostTaskGuard, interval: float | None = None) -> threading.Thread:
    """Run ``guard.check()`` every few seconds on a background thread until the run ends."""
    interval = float(os.environ.get("CODEHUNTER_LOST_CHECK_SECONDS", "10")) if interval is None else interval
    stop = threading.Event()

    def loop() -> None:
        try:
            while not stop.wait(interval):
                try:
                    if not guard.check():
                        break
                except Exception:                                    # Redis or the database blinked: look again next time
                    continue
        finally:
            guard.rt.store.close()                                   # this thread's own database connection
            with _lock:
                _guards.pop(guard.run, None)

    thread = threading.Thread(target=loop, name=f"codehunter-guard-{guard.run}", daemon=True)
    with _lock:
        _guards[guard.run] = (thread, stop)
    thread.start()
    return thread


def stop_guards() -> None:
    with _lock:
        running = list(_guards.values())
    for _, stop in running:
        stop.set()
    for thread, _ in running:
        thread.join(30)


def choose_executor(wanted: str, settings: Settings) -> tuple[str, str]:
    """('celery'|'inline', why). ``auto`` uses Celery only if Redis answers AND a worker is listening."""
    if wanted == "inline":
        return "inline", "requested"
    if wanted == "celery":
        return "celery", "requested" if workers_online() else "requested (warning: no worker answered, tasks will wait in the queue)"
    try:
        import celery  # noqa: F401
    except ImportError:
        return "inline", "celery is not installed (from the codehunter folder: pip install -e '.[ai]')"
    if not broker_up(settings.redis_url):
        return "inline", f"no Redis at {settings.redis_url}"
    online = workers_online()
    if not online:
        return "inline", "Redis is up but no Celery worker is running (start one with: hunt worker)"
    return "celery", f"{len(online)} worker(s) online"


def _inline_pool(threads: int) -> ThreadPoolExecutor:
    with _lock:
        if _pool.get("size") != threads:
            _pool["pool"] = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="codehunter")
            _pool["size"] = threads
        return _pool["pool"]


def shutdown_pool() -> None:
    """Stop the review threads (and so close the database connections they hold, which Windows needs before a folder can be deleted)."""
    stop_guards()
    with _lock:
        pool = _pool.pop("pool", None)
        _pool.pop("size", None)
    if pool is not None:
        pool.shutdown(wait=True)


def require_agent_packages() -> None:
    """The review agent is a LangGraph graph over LangChain messages. Say so up front instead of failing once per file."""
    import importlib
    for module in ("langgraph.graph", "langchain_core.messages"):
        importlib.import_module(module)


def already_reviewed(store, repo_path: str, repo_id: str, rev: str = "HEAD") -> dict | None:
    """The newest run, if it already covers this very commit and finished cleanly (or is still running).

    ``hunt review`` and the dashboard's "Review now" use it, so asking again without a new commit shows the review that is
    already there and adds no duplicate run. The answer has the same keys as ``start_review``, plus ``unchanged`` (it is
    finished), ``running`` and ``reviewed_at``. ``--force`` / ``force`` skip the check."""
    from .repo import Repository
    try:
        commit = Repository(repo_path).resolve_commit(rev)
    except Exception:                                        # unknown revision etc.: let the normal path report it
        return None
    latest = store.latest_run(repo_id)
    if not latest or latest["commit_sha"] != commit or latest["status"] not in ("done", "running"):
        return None
    running = latest["status"] == "running"
    return {"run": latest["id"], "repo": repo_id, "commit": commit, "files": latest["total"],
            "queued": 0, "reused": latest["total"], "executor": "none",
            "why": "this commit is being reviewed right now" if running else "nothing has changed since this commit was reviewed",
            "queue_error": "", "unchanged": not running, "running": running, "reviewed_at": latest["started"]}


def start_review(path: str = ".", rev: str = "HEAD", *, executor: str = "auto", force: bool = False,
                 settings: Settings | None = None, threads: int = 4) -> dict:
    """Index ``rev`` and queue a review of every file that needs one. Returns at once; see ``wait_for_run``."""
    from .repo import Repository
    require_agent_packages()
    s = settings or Settings.from_env()
    rt = get_runtime(s)
    repo = Repository.discover(path)
    repo_id = indexer.repo_id_for(repo)
    stats = indexer.index_commit(repo, rt.store, rt.embedder, repo_id, rev)
    plan, commit = stats["plan"], stats["commit"]
    rollup = project_rollup(rt.store, repo_id)
    files = rt.store.file_map(repo_id)
    facts = rt.store.facts_for(repo_id, analysis.FACTS_VERSION)
    reviewable = sorted(p for p in files if p in facts)
    touched = set(plan.changed) | set(plan.renamed) | set(stats["touched"])

    run = rt.store.start_run(repo_id, commit, len(reviewable))
    rt.store.update_run_summary(run, {"index": {k: v for k, v in stats.items() if k not in ("plan", "touched")}})
    jobs, reused = [], 0
    for p in reviewable:
        project = slice_for(rollup, p)
        sig = slice_signature(project)
        if p not in touched and not force:
            prev = rt.store.last_review_for_blob(repo_id, files[p])
            if prev and prev["data"].get("sig") == sig and prev["data"].get("path") == p:
                rt.store.save_review(run, p, files[p], "ok", {**prev["data"], "reused": True}, 0.0)
                reused += 1
                continue
        jobs.append(dict(run=run, repo_path=repo.work_tree, repo_id=repo_id, path=p, blob=files[p], project=project, sig=sig))
    if not reviewable:
        rt.store.finish_run(run, "done", rt.store.get_run(run)["summary"])
    elif not jobs:
        finalize_run(rt.store, run)

    mode, why = choose_executor(executor, s) if jobs else ("none", "nothing to review")
    queue_error = ""
    if mode == "celery":
        try:
            from .celery_app import QUEUE
            from .tasks import review_file_task
            rt.store.update_run_summary(run, {"executor": mode, "queued": len(jobs), "reused": reused})   # before any task can finish
            for job in jobs:
                review_file_task.apply_async(kwargs=job, queue=QUEUE)
        except Exception as exc:                                  # the queue is down: do the work here instead
            mode, why = "inline", f"could not reach the queue ({type(exc).__name__}); reviewing in this process"
            queue_error = why
    if mode == "celery":
        start_guard(LostTaskGuard(run, jobs, s, queue=QUEUE))      # sends a file again if Redis loses its task
    if mode != "celery":
        rt.store.update_run_summary(run, {"executor": mode, "queued": len(jobs), "reused": reused})
    if mode == "inline":
        pool = _inline_pool(threads)
        for job in jobs:
            pool.submit(review_task, settings=s, **job)
    return {"run": run, "repo": repo_id, "commit": commit, "files": len(reviewable), "queued": len(jobs), "reused": reused,
            "executor": mode, "why": why, "queue_error": queue_error,
            "index": {k: v for k, v in stats.items() if k not in ("plan", "touched")}}


def wait_for_run(run: str, settings: Settings | None = None, timeout: float = 1800.0, progress=None) -> dict:
    rt = get_runtime(settings)
    deadline, last = time.time() + timeout, -1
    while True:
        row = rt.store.get_run(run)
        if row is None:
            raise KeyError(run)
        if progress and row["done"] != last:
            progress(row["done"], row["total"])
            last = row["done"]
        if row["status"] != "running":
            return row
        if time.time() > deadline:
            raise TimeoutError(f"run {run} did not finish within {timeout:.0f}s ({row['done']}/{row['total']} files)")
        time.sleep(0.2)
