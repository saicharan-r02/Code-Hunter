"""The review commands: ordinary commands next to ``init``, ``add`` and ``commit``, not a separate tool.

    hunt scan            quick offline scan of this repository (no database, no model, no setup)
    hunt review          index the latest commit and review only the files that changed
    hunt findings        print the findings of the latest review
    hunt reviews         the reviews so far and what the memory holds
    hunt index           update the memory for a commit without reviewing
    hunt serve           the web dashboard, JSON API and GitHub webhook
    hunt worker          a Celery worker (start several, on one machine or many)
    hunt watch           register this repository (and the GitHub name its pushes arrive as)
    hunt forget          take this repository out of the dashboard and the review memory (files and commits stay)
    hunt auto on         review in the background after every `hunt commit`
    hunt doctor          check every part (database, Redis, workers, local model) and say what to fix
    hunt selftest        build a throw-away project and prove the whole program works on this computer

``commit``, ``status``, ``show`` and ``log --reviews`` use the same checks, so the Git commands and the review are one flow.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import sys

from .settings import RemoteModelRefused, Settings


def _guarded(func):
    """Turn the two expected failures (a refused remote model, a missing optional package) into a plain message."""
    @functools.wraps(func)
    def run(args) -> int:
        try:
            return func(args)
        except RemoteModelRefused as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        except ImportError as exc:
            name = getattr(exc, "name", "") or str(exc)
            print(f"error: a package CodeHunter needs is missing ({name}).\n"
                  "       Install them all with:  python -m pip install langchain-core langgraph langchain-ollama \"celery[redis]\" redis \"psycopg[binary]\"\n"
                  "       (from the project folder, `python -m pip install -e \".[ai]\"` does the same). `hunt scan` needs none of them.",
                  file=sys.stderr)
            return 1
    return run


def register(add) -> None:
    """Add the review commands to the one command table. ``add(name, func, help)`` is main.py's own helper."""
    def _add(name, func, help):
        return add(name, _guarded(func), help)

    p = _add("scan", cmd_scan, "find unused code, dead functions and duplicates (offline, nothing to set up)")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--rev", default="HEAD", help="commit to scan (default HEAD)")
    p.add_argument("--worktree", action="store_true", help="scan the files on disk, including uncommitted changes")
    p.add_argument("--low", action="store_true", help="also show low-confidence dead-function findings")
    p.add_argument("--min-lines", type=int, default=6, help="smallest duplicated block to report (default 6)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fail", action="store_true", help="exit with status 1 if anything is found (for CI)")

    p = _add("review", cmd_review, "review the files the latest commit changed, with memory, a model and helper suggestions")
    p.add_argument("--rev", default="HEAD")
    p.add_argument("--executor", choices=["auto", "celery", "inline"], default="auto",
                   help="auto: Celery if Redis and a worker are up, otherwise threads here")
    p.add_argument("--threads", type=int, default=4, help="threads for the inline executor")
    p.add_argument("--force", action="store_true", help="review every file again, even if this commit was already reviewed")
    p.add_argument("--no-wait", action="store_true", help="queue the work and return")
    p.add_argument("--background", action="store_true", help="do all of this in a detached process (used by `auto on`)")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--code", action="store_true", help="print the suggested helper functions in full")
    p.add_argument("--json", action="store_true")

    p = _add("findings", cmd_findings, "print the findings of the latest review")
    p.add_argument("--run", help="run id (default: the latest for this repository)")
    p.add_argument("--all", action="store_true", help="include findings the model dismissed")
    p.add_argument("--code", action="store_true")
    p.add_argument("--json", action="store_true")

    _add("reviews", cmd_reviews, "the reviews of this repository so far, and what the memory holds")

    p = _add("index", cmd_index, "update the memory (analysis + embeddings) for a commit, without a review")
    p.add_argument("--rev", default="HEAD")

    p = _add("serve", cmd_serve, "web dashboard, JSON API and GitHub webhook")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)

    p = _add("worker", cmd_worker, "run a Celery worker that reviews files from the Redis queue")
    p.add_argument("-c", "--concurrency", type=int, default=0, help="files reviewed at once (default: number of CPUs)")
    p.add_argument("--pool", choices=["prefork", "threads", "solo"], help="default: prefork; threads on Windows")
    p.add_argument("--name", default="")

    p = _add("watch", cmd_watch, "register this repository for the dashboard; --remote links it to GitHub pushes")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--remote", default="", help="GitHub owner/name whose pushes should be reviewed")
    p.add_argument("--branch", default="", help="the branch to review (default: the current one)")

    p = _add("forget", cmd_forget, "take this repository out of the dashboard and the review memory (your files and commits are not touched)")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--all", action="store_true", help="forget every repository the dashboard knows")

    p = _add("auto", cmd_auto, "review automatically after every commit (on, off, status)")
    p.add_argument("action", choices=["on", "off", "status"])

    _add("doctor", cmd_doctor, "check every part and say how to fix what is missing")

    p = _add("selftest", cmd_selftest, "prove the whole program works on this computer (Git engine, review, dashboard)")
    p.add_argument("--quick", action="store_true", help="skip the optional parts (Ollama, Redis workers, PostgreSQL)")
    p.add_argument("--keep", action="store_true", help="keep the temporary project and databases to look at")


# ------------------------------------------------------------------ scan (no database)
def _read_files(path: str, rev: str, worktree: bool) -> tuple[dict[str, bytes], str]:
    from . import indexer
    from .analysis import language_of
    root = os.path.abspath(path)
    from .repo import Repository, repo_dirname
    if not worktree and os.path.isdir(os.path.join(root, repo_dirname())):
        repo = Repository(root)
        try:
            commit = repo.read_commit(repo.resolve_commit(rev))
            flat = repo.flatten_tree(commit.tree)
            return {p: repo.objects.read(sha)[1] for p, (mode, sha) in flat.items() if indexer.eligible(p, mode)}, f"commit {rev}"
        except Exception:
            pass                                                     # no commits yet: look at the files on disk
    files = {}
    for here, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in indexer.SKIP_DIRS and not d.startswith(".")]
        for name in names:
            rel = os.path.relpath(os.path.join(here, name), root).replace(os.sep, "/")
            if language_of(rel) and indexer.eligible(rel, "100644"):
                with open(os.path.join(here, name), "rb") as f:
                    files[rel] = f.read()
    return files, "files on disk"


def cmd_scan(args) -> int:
    from . import analysis
    files, source = _read_files(args.path, args.rev, args.worktree)
    result = analysis.analyze_project(files, include_low=args.low, min_lines=args.min_lines)
    found = len(result["findings"]) + len(result["clones"])
    if args.json:
        print(json.dumps(result, indent=2))
        return 1 if (args.fail and found) else 0
    print(f"CodeHunter quick scan of {result['files']} files ({source}); offline: no database, no model")
    for f in result["findings"]:
        print(f"  {f['path']}:{f['line']:<5} {f['kind']:<16} {f['message']}  [{f['confidence']}]")
    for c in result["clones"]:
        places = ", ".join(f"{o['path']}:{o['start']}-{o['end']}" for o in c["occurrences"])
        print(f"  duplicate        {c['lines']} lines x{len(c['occurrences'])}: {places}")
    for path, error in sorted(result["parse_errors"].items()):
        print(f"  (could not parse {path}: {error})")
    print(f"{len(result['findings'])} findings, {len(result['clones'])} duplicate groups."
          + ("" if found else " Nothing found.")
          + "  `hunt review` adds the model, memory and helper-function suggestions.")
    return 1 if (args.fail and found) else 0


# ------------------------------------------------------------------ index / review / show / status
def _repo_and_id():
    from .repo import Repository
    from . import indexer
    repo = Repository.discover(".")
    return repo, indexer.repo_id_for(repo)


def cmd_index(args) -> int:
    from . import indexer, pipeline
    repo, repo_id = _repo_and_id()
    rt = pipeline.get_runtime()
    stats = indexer.index_commit(repo, rt.store, rt.embedder, repo_id, args.rev)
    print(f"indexed {stats['commit'][:7]} with {stats['embedder']}: {stats['files']} files "
          f"({stats['added']} new, {stats['modified']} changed, {stats['renamed']} renamed, {stats['removed']} removed, {stats['unchanged']} unchanged)")
    print(f"work done: {stats['analysed']} files analysed, {stats['embedded_chunks']} code pieces embedded, {stats['seconds']}s")
    return 0


def cmd_review(args) -> int:
    from . import pipeline, triggers
    from .report import render_text, run_report
    settings = Settings.from_env()
    if args.background:
        extra = ["--rev", args.rev, "--executor", args.executor, "--quiet"] + (["--force"] if args.force else [])
        log = os.path.join(settings.home, "review.log")
        pid = triggers.spawn_background(["review", *extra], log)
        if not args.quiet:
            print(f"review started in the background (process {pid}); progress is written to {log}")
        return 0
    same = None
    if not args.force:                                    # the same commit, nothing new: show that review, add no new run
        pipeline.require_agent_packages()
        repo, repo_id = _repo_and_id()
        same = pipeline.already_reviewed(pipeline.get_runtime(settings).store, repo.work_tree, repo_id, args.rev)
    info = same or pipeline.start_review(".", args.rev, executor=args.executor, force=args.force, settings=settings, threads=args.threads)
    if not args.quiet:
        note = sys.stderr if args.json else sys.stdout
        print(f"run {info['run']}: {info['queued']} of {info['files']} files need a review ({info['reused']} reused from the last review); "
              f"executor: {info['executor']} - {info['why']}", file=note)
        if same:
            print(f"no new run was added: this is the review of commit {info['commit'][:7]} that is already in the list "
                  f"(use `hunt review --force` to review every file again)", file=note)
    if args.no_wait:
        if args.json:
            print(json.dumps(info, default=str))
        return 0

    def progress(done, total):
        if not args.quiet and not args.json:
            print(f"\r  reviewed {done}/{total}", end="", flush=True)
    showing = not args.quiet and not args.json
    row = pipeline.wait_for_run(info["run"], settings, progress=None if same else progress)   # a saved review: nothing is running
    if showing and not same:
        print()
    rt = pipeline.get_runtime(settings)
    report = run_report(rt.store, info["run"])
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    elif not args.quiet:
        print(render_text(report, show_code=args.code, saved=bool(same)))
    else:
        print(f"run {info['run']} finished: {report['totals']['confirmed']} confirmed findings")
    return 0 if row["status"] in ("done", "done-with-errors") else 1


def cmd_findings(args) -> int:
    from . import pipeline
    from .report import render_text, run_report
    rt = pipeline.get_runtime()
    run = args.run
    if not run:
        _, repo_id = _repo_and_id()
        latest = rt.store.latest_run(repo_id)
        if latest is None:
            print("no review yet: run `hunt review` first", file=sys.stderr)
            return 1
        run = latest["id"]
    report = run_report(rt.store, run, include_dismissed=args.all)
    if report is None:
        print(f"no run called {run}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, default=str) if args.json else render_text(report, show_code=args.code))
    return 0


def _mask(url: str) -> str:
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return url


def cmd_reviews(args) -> int:
    from . import pipeline
    rt = pipeline.get_runtime()
    _, repo_id = _repo_and_id()
    counts = rt.store.counts(repo_id)
    print(f"repository     {repo_id}")
    print(f"database       {rt.store.kind}  {_mask(rt.settings.db_url)}")
    print(f"embeddings     {rt.embedder.name}   reviewer: {'local model ' + rt.settings.chat_model if rt.llm is not None else 'offline rules (no local model reachable)'}")
    print(f"remembered     {counts['files']} files, {counts['chunks']} code pieces")
    runs = rt.store.runs(repo_id, 5)
    if not runs:
        print("reviews        none yet")
    for r in runs:
        s = r["summary"]
        print(f"review {r['id']}  {r['commit_sha'][:7]}  {r['status']:<16} {r['done']}/{r['total']} files  "
              f"queued {s.get('queued', '?')} reused {s.get('reused', '?')}  {s.get('executor', '')}")
    return 0


# ------------------------------------------------------------------ serve / worker / add / hook
def cmd_serve(args) -> int:
    from .server import serve
    return serve(args.host, args.port)


def redis_hint(settings: Settings) -> str:
    """One clear sentence when Redis cannot be reached, or "" when it answers (so the worker does not start with 100 red errors)."""
    from . import pipeline
    if pipeline.broker_up(settings.redis_url, timeout=2.0):
        return ""
    return (f"Redis does not answer at {settings.redis_url}. Start it first (with Docker: `docker start ch-redis`, or "
            "`docker compose start redis`), or set CODEHUNTER_REDIS_URL to the right address. The worker will keep trying.")


def cmd_worker(args) -> int:
    from .celery_app import app
    import multiprocessing
    hint = redis_hint(Settings.from_env())
    if hint:
        print(hint, file=sys.stderr)
    pool = args.pool or ("threads" if os.name == "nt" else "prefork")
    argv = ["worker", "-Q", "codehunter", "--pool", pool, "-c", str(args.concurrency or multiprocessing.cpu_count()),
            "--loglevel", "info", "-n", (args.name or "codehunter") + "@%h"]
    print(f"starting a CodeHunter worker ({pool} pool); press Ctrl+C to stop", file=sys.stderr)
    app.worker_main(argv)
    return 0


def cmd_watch(args) -> int:
    from . import pipeline, triggers
    info = triggers.register_repo(pipeline.get_runtime().store, args.path, args.remote, args.branch)
    print(f"registered {info['id']} at {info['path']}")
    if args.remote:
        print(f"pushes to GitHub repository {args.remote} (branch {info['branch'] or 'default'}) will be reviewed by the webhook")
    return 0


def cmd_forget(args) -> int:
    """Remove a repository from the dashboard (its runs, reviews and memory). Nothing in the project folder is touched."""
    from . import indexer, pipeline
    from .repo import Repository
    store = pipeline.get_runtime().store
    if args.all:
        targets = [(r["id"], r["name"]) for r in store.repos()]
        if not targets:
            print("the dashboard has no repositories: nothing to forget")
            return 0
    else:
        repo = Repository.discover(args.path)
        repo_id = indexer.repo_id_for(repo)
        name = os.path.basename(os.path.abspath(repo.work_tree))
        if repo_id not in {r["id"] for r in store.repos()}:
            print(f"{name} is not in the dashboard: nothing to forget")
            return 0
        targets = [(repo_id, name)]
    for repo_id, name in targets:
        runs = len(store.runs(repo_id, limit=1_000_000))
        store.forget_repo(repo_id)
        print(f"forgot {name}: {runs} review run{'s' if runs != 1 else ''} removed from the dashboard and the review memory "
              f"(your files and commits were not touched)")
    return 0


def cmd_auto(args) -> int:
    from . import triggers
    repo, _ = _repo_and_id()
    path = triggers.hook_path(repo)
    try:
        if args.action == "on":
            triggers.install_hook(repo)
            print(f"automatic review is on: every commit now starts a background review of that commit\n(it uses the post-commit hook {path})")
        elif args.action == "off":
            print("automatic review is off" if triggers.uninstall_hook(repo) else "automatic review was not on")
        else:
            print(f"automatic review: {'on' if triggers.hook_installed(repo) else 'off'} (post-commit hook {path})")
    except FileExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


# ------------------------------------------------------------------ doctor
def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def cmd_doctor(args) -> int:
    from . import pipeline
    from .llm import has_model, ollama_models
    s = Settings.from_env()
    problems = 0

    def line(ok, name, detail, fix=""):
        nonlocal problems
        print(f"  [{'ok' if ok else '--'}] {name:<22} {detail}")
        if not ok and fix:
            print(f"        fix: {fix}")
        problems += 0 if ok else 1
    print("CodeHunter doctor")
    print(" Python packages")
    for module, label, extra in (("langchain_core", "LangChain", "langchain-core"), ("langgraph", "LangGraph", "langgraph"),
                                 ("langchain_ollama", "LangChain Ollama", "langchain-ollama"), ("celery", "Celery", "celery[redis]"),
                                 ("redis", "redis client", "redis"), ("psycopg", "PostgreSQL driver", "psycopg[binary]")):
        needed = " (needed by `hunt review`)" if module in ("langchain_core", "langgraph") else ""
        line(_has(module), label, "installed" if _has(module) else "missing", f"python -m pip install \"{extra}\"{needed}")
    print(" Database")
    try:
        from .store import Store
        store = Store(s.db_url)
        detail = store.kind + "  " + _mask(s.db_url)
        if store.kind == "postgres":
            ext = store.db.one("SELECT extversion FROM pg_extension WHERE extname='vector'")
            detail += f"  pgvector {ext['extversion'] if ext else 'NOT installed'}"
        line(True, "memory database", detail)
        store.close()
    except Exception as exc:
        line(False, "memory database", f"{type(exc).__name__}: {str(exc)[:120]}", "check CODEHUNTER_DATABASE_URL (postgresql://user:pw@host/db) or unset it to use SQLite")
    print(" Queue")
    up = pipeline.broker_up(s.redis_url)
    line(up, "Redis", s.redis_url + (" answers" if up else " does not answer"), "start Redis (docker compose up redis) or ignore: reviews then run in threads")
    workers = pipeline.workers_online() if up and _has("celery") else []
    line(bool(workers), "Celery workers", ", ".join(workers) if workers else "none running", "hunt worker   (open a second terminal)")
    print(" Local model")
    try:
        from .settings import ensure_local_url
        ensure_local_url(s.ollama_url, s.allow_remote)
        line(True, "address is local", s.ollama_url)
        models = ollama_models(s.ollama_url)
        line(models is not None, "Ollama", "answers" if models is not None else "does not answer", "install Ollama and run `ollama serve`; without it CodeHunter uses offline rules")
        if models is not None:
            line(has_model(models, s.chat_model), "review model", s.chat_model, f"ollama pull {s.chat_model}")
            line(has_model(models, s.embed_model), "embedding model", s.embed_model, f"ollama pull {s.embed_model}")
    except RemoteModelRefused as exc:
        line(False, "address is local", str(exc))
    print(" Webhook")
    line(bool(s.webhook_secret), "webhook secret", "set" if s.webhook_secret else "not set", "set CODEHUNTER_WEBHOOK_SECRET (the same string you give GitHub) before using the webhook")
    print(f"\n{'Everything is ready.' if not problems else str(problems) + ' item(s) marked -- are optional unless you want that part; reviews still work offline.'}")
    return 0


def cmd_selftest(args) -> int:
    from . import selftest
    return selftest.main(quick=args.quick, keep=args.keep)
