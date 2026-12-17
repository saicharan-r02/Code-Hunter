"""``hunt selftest``: proves on THIS computer that the whole program works, as one program.

It builds a small throw-away project **with codehunter itself** (your own files are never touched), then walks the chain
the way you would use it:

  Git engine   the 7 'Build your own Git' stages, init/add/commit/log, and real git as a cross-check if it is installed
  Review       `commit` and `status` report findings, `scan`, `review`, "nothing changed -> nothing re-reviewed",
               "one file changed -> one file re-reviewed", "fix a finding -> it disappears", `log --reviews`, `auto on`,
               the dashboard server and the GitHub-webhook signature check
  Optional     a real Ollama model, Redis + Celery workers, PostgreSQL + pgvector (each only when it is set up)

Every line says ok, FAIL (with the reason) or skip (that part is not set up here, which is not an error).
The exit status is 1 if anything failed.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import hooks
from .settings import Settings

A_PY = """import os


def total(rows, tax):
    unused_total = 0
    subtotal = 0
    for row in rows:
        subtotal += row.price * row.qty
    if subtotal > 100:
        subtotal -= 10
    return subtotal * (1 + tax)
"""

B_PY = """def cost(items, vat):
    amount = 0
    for item in items:
        amount += item.price * item.qty
    if amount > 100:
        amount -= 10
    return amount * (1 + vat)


print(cost([], 0.2))
"""

C_PY = """def solo():
    return 1


print(solo())
"""

SECRET = "selftest-webhook-secret"
EXPECTED_KINDS = ("unused-import", "unused-variable", "dead-function")


class Failure(AssertionError):
    """A check ran and the answer was wrong."""


class Skip(Exception):
    """This part is not set up on this computer. Not an error."""


def hosting_names(hosted_dir: str) -> list:
    from .hosting import HostedRepos
    return HostedRepos(hosted_dir).names()


def expect(condition, message: str) -> None:
    if not condition:
        raise Failure(message)


class Runner:
    def __init__(self) -> None:
        self.count = {"ok": 0, "FAIL": 0, "skip": 0}
        self.icons = {"ok": "✓", "FAIL": "✗", "skip": "-"}
        try:
            "✓✗".encode(sys.stdout.encoding or "ascii")
        except (UnicodeEncodeError, LookupError):
            self.icons = {"ok": "ok", "FAIL": "FAIL", "skip": "-"}

    def heading(self, title: str) -> None:
        print(f"\n {title}", flush=True)

    def step(self, label: str, fn) -> str:
        try:
            detail, status = fn() or "", "ok"
        except Skip as exc:
            detail, status = str(exc), "skip"
        except Failure as exc:
            detail, status = str(exc), "FAIL"
        except Exception as exc:                                         # a crash is a failed check, never a traceback
            detail, status = f"{type(exc).__name__}: {exc}", "FAIL"
        self.count[status] += 1
        lines = detail.splitlines() or [""]
        print(f"  {self.icons[status]:<4} {label:<24} {lines[0]}", flush=True)
        for extra in lines[1:]:
            print(f"       {'':<24} {extra}", flush=True)
        return status


class Lab:
    """The throw-away project and what the checks share."""

    def __init__(self, keep: bool = False) -> None:
        self.keep = keep
        self.root = tempfile.mkdtemp(prefix="codehunter-selftest-")
        self.repo = os.path.join(self.root, "project")
        os.makedirs(self.repo)
        home = os.path.join(self.root, "home")
        # the commands run below read the same memory the in-process reviews write, whatever the person's own settings are
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "CODEHUNTER_HOME": home, "CODEHUNTER_DATABASE_URL": "",
                    "CODEHUNTER_NO_REVIEW": ""}
        self.offline = Settings(home=home, database_url="", llm="offline", embeddings="hash",
                                redis_url="redis://127.0.0.1:9/0", webhook_secret=SECRET)
        self.first_commit_output = ""
        self.last_commit_output = ""
        self.head = ""
        self.run_id = ""
        self.repo_id = ""
        self.ai_ready = True

    # ------------------------------------------------------------------ helpers
    def codehunter(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run([*hooks.codehunter_command(), *args], cwd=self.repo, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=self.env, timeout=180)
        if check and proc.returncode != 0:
            raise Failure(f"`hunt {' '.join(args)}` failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        return proc

    def write(self, name: str, text: str) -> None:
        """Files are written the way Windows tools write them: a.py with a UTF-8 byte-order mark, b.py with CRLF line endings."""
        data = text.replace("\n", "\r\n").encode() if name == "b.py" else text.encode()
        with open(os.path.join(self.repo, name), "wb") as f:
            f.write((b"\xef\xbb\xbf" if name == "a.py" else b"") + data)

    def commit(self, message: str) -> str:
        self.codehunter("add", ".")
        self.last_commit_output = self.codehunter("commit", "-m", message).stdout
        self.head = self.codehunter("rev-parse", "HEAD").stdout.strip()
        return self.head

    def review(self, settings: Settings, executor: str = "inline", force: bool = False, timeout: float = 300) -> tuple[dict, dict, dict]:
        from . import pipeline
        from .report import run_report
        info = pipeline.start_review(self.repo, settings=settings, executor=executor, force=force)
        self.repo_id = info["repo"]
        row = pipeline.wait_for_run(info["run"], settings, timeout=timeout)
        self.run_id = info["run"]
        report = run_report(pipeline.get_runtime(settings).store, info["run"])
        return info, row, report

    def cleanup(self) -> None:
        try:
            import gc
            from . import pipeline
            pipeline.shutdown_pool()
            pipeline.forget_runtimes()
            gc.collect()                                              # let go of the database files before deleting them (Windows)
        except Exception:
            pass
        if self.keep:
            print(f"\nThe temporary project and its databases were kept in {self.root}")
        else:
            shutil.rmtree(self.root, ignore_errors=True)

    # ------------------------------------------------------------------ the Git engine
    def stages(self) -> str:
        proc = subprocess.run([*hooks.codehunter_command(), "selfcheck", "--offline"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=self.env, timeout=300)
        text = (proc.stdout or "") + (proc.stderr or "")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        expect(proc.returncode == 0, "`hunt selfcheck` failed:\n" + "\n".join(ln for ln in lines if "✗" in ln or "FAIL" in ln or "fail" in ln)[:600])
        return (lines[-1].rstrip(".") if lines else "the stages passed") + "; stage 7 (the clone) needs the internet: `hunt selfcheck` includes it"

    def init_and_commit(self) -> str:
        self.codehunter("init")
        self.codehunter("config", "user.name", "CodeHunter selftest")
        self.codehunter("config", "user.email", "selftest@example.invalid")
        for name, text in (("a.py", A_PY), ("b.py", B_PY), ("c.py", C_PY)):
            self.write(name, text)
        sha = self.commit("selftest: first commit")
        self.first_commit_output = self.last_commit_output
        expect(len(sha) == 40, f"`hunt rev-parse HEAD` did not print a commit id: {sha!r}")
        expect("selftest: first commit" in self.codehunter("log", "--oneline").stdout, "`hunt log` does not show the commit")
        expect(self.codehunter("cat-file", "-t", sha).stdout.strip() == "commit", "HEAD is not a commit object")
        return f"3 files committed as {sha[:7]} (one with a byte-order mark, one with CRLF, as Windows tools write them)"

    def real_git_agrees(self) -> str:
        git = shutil.which("git")
        if not git:
            raise Skip("real git is not installed, so there is nothing to compare with (optional)")
        from .repo import repo_dirname
        own = f"--git-dir={os.path.join(self.repo, repo_dirname())}"      # the repository is hunt's own folder: point git at it
        fsck = subprocess.run([git, own, "fsck", "--strict"], cwd=self.repo, capture_output=True, text=True)
        expect(fsck.returncode == 0, "real `git fsck` rejects the repository codehunter wrote: " + (fsck.stderr or fsck.stdout).strip()[:300])
        theirs = subprocess.run([git, own, "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()
        expect(theirs == self.head, f"real git reads HEAD as {theirs[:7]} but codehunter says {self.head[:7]}")
        return f"`git fsck --strict` is clean on the {repo_dirname()} folder and real git reads the same commit id"

    # ------------------------------------------------------------------ the review, inside the Git commands
    def commit_and_status_report(self) -> str:
        out = self.first_commit_output
        expect("CodeHunter:" in out and "unused-import" in out and "a.py:1" in out,
               "`commit` did not report the unused import in a.py. It printed:\n" + out[-400:])
        with open(os.path.join(self.repo, "d.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write("import json\n")
        try:
            status = self.codehunter("status").stdout
        finally:
            os.remove(os.path.join(self.repo, "d.py"))
        expect("CodeHunter:" in status and "d.py:1" in status, "`status` did not report the unused import in the new file d.py. It printed:\n" + status[-400:])
        quiet = self.codehunter("status").stdout
        expect("CodeHunter:" not in quiet, "`status` reported findings for a clean working tree")
        return "`commit` and `status` report findings in the files you change, with no setup"

    # ------------------------------------------------------------------ the review, offline
    def packages(self) -> str:
        import importlib
        missing = []
        for module, package in (("langgraph.graph", "langgraph"), ("langchain_core.messages", "langchain-core")):
            try:
                importlib.import_module(module)
            except ImportError:
                missing.append(package)
        if missing:
            self.ai_ready = False
            raise Failure(f"missing: {', '.join(missing)}.\nFix: python -m pip install langchain-core langgraph langchain-ollama \"celery[redis]\" redis \"psycopg[binary]\"")
        return "LangChain and LangGraph are installed"

    def scan(self) -> str:
        proc = self.codehunter("scan", "--json")
        result = json.loads(proc.stdout)
        kinds = {f["kind"] for f in result["findings"]}
        missing = [k for k in EXPECTED_KINDS if k not in kinds]
        expect(not missing, f"the scan did not find: {', '.join(missing)} (found: {', '.join(sorted(kinds)) or 'nothing'})")
        places = {o["path"] for c in result["clones"] for o in c["occurrences"]}
        expect({"a.py", "b.py"} <= places, f"the scan missed the block copied between a.py and b.py (duplicates seen in: {sorted(places) or 'nowhere'})")
        return f"{len(result['findings'])} findings and {len(result['clones'])} duplicate group, as planted"

    def first_review(self) -> str:
        self.need_ai()
        started = time.time()
        info, row, report = self.review(self.offline)
        expect(row["status"] == "done", f"the run ended as '{row['status']}': {[f['error'] for f in report['files'] if f['error']][:1]}")
        expect(info["files"] == 3 and info["queued"] == 3, f"expected 3 files reviewed, got {info['queued']} of {info['files']}")
        totals = report["totals"]
        dups = report["duplicates"]
        expect(dups and dups[0].get("suggestion"), "the duplicate came with no suggested helper function")
        helper = dups[0]["suggestion"]
        expect(helper.get("verified"), "the suggested helper was not verified")
        compile(helper["code"], "<helper>", "exec")                      # a helper that does not even compile would be useless
        shown = totals["confirmed"] + totals["unverified"]
        return f"3 files reviewed in {time.time() - started:.1f}s: {shown} findings; helper `{helper['name']}` compiles"

    def history_shows_review(self) -> str:
        self.need_ai()
        log = self.codehunter("log", "--reviews").stdout
        expect("CodeHunter:" in log and "finding" in log, "`hunt log --reviews` does not show the review of the commit. It printed:\n" + log[-400:])
        shown = self.codehunter("show", self.head).stdout
        expect("CodeHunter review:" in shown, "`hunt show` does not mention the review of that commit")
        return "`log --reviews` and `show` read the review back from the commit's own history"

    def nothing_changed(self) -> str:
        self.need_ai()
        info, row, _ = self.review(self.offline)
        expect(row["status"] == "done", f"the run ended as '{row['status']}'")
        expect(info["queued"] == 0 and info["reused"] == 3,
               f"nothing changed, yet {info['queued']} file(s) were reviewed again (reused {info['reused']} of 3)")
        return "0 of 3 files reviewed again, all 3 reused from the last review"

    def one_file_changed(self) -> str:
        self.need_ai()
        self.write("c.py", C_PY.replace("return 1", "return 2"))
        sha = self.commit("selftest: change c.py")
        info, row, _ = self.review(self.offline)
        expect(row["status"] == "done", f"the run ended as '{row['status']}'")
        expect(row["commit_sha"] == sha, "the review is for a different commit than HEAD")
        expect(info["queued"] == 1 and info["reused"] == 2,
               f"one file changed, but {info['queued']} were reviewed and {info['reused']} reused (should be 1 and 2)")
        return "changed 1 of 3 files: 1 reviewed, 2 reused. Only what changed was reviewed"

    def fix_removes_findings(self) -> str:
        self.need_ai()
        self.write("a.py", A_PY.replace("import os\n\n\n", "").replace("    unused_total = 0\n", ""))
        self.commit("selftest: remove the unused import and variable")
        info, row, report = self.review(self.offline)
        expect(row["status"] == "done", f"the run ended as '{row['status']}'")
        kinds = {f["kind"] for r in report["files"] if r["path"] == "a.py" for f in r["findings"]}
        expect("unused-import" not in kinds and "unused-variable" not in kinds,
               f"a.py was fixed but the report still lists: {', '.join(sorted(kinds & {'unused-import', 'unused-variable'}))}")
        return f"fixed a.py: its unused-import and unused-variable findings are gone ({info['queued']} file(s) reviewed)"

    def hooks_work(self) -> str:
        from . import triggers
        from .repo import Repository
        repo = Repository.discover(self.repo)
        path = triggers.install_hook(repo)
        expect(os.path.isfile(path) and triggers.hook_installed(repo), "`hunt auto on` did not write the post-commit hook")
        expect(triggers.uninstall_hook(repo) and not triggers.hook_installed(repo), "`hunt auto off` did not remove it")
        if os.name == "nt" and hooks.find_sh() is None:
            raise Skip("hook install and remove work, but running hooks needs `sh`: install Git for Windows")
        mark = "# selftest hook"
        hooks.install_hook(repo, "post-commit", f"#!/bin/sh\n{mark}\necho ran > hook-ran.txt\n", mark, "the selftest")
        try:
            self.write("c.py", C_PY.replace("return 1", "return 3"))
            self.commit("selftest: trigger the hook")
        finally:
            hooks.uninstall_hook(repo, "post-commit", mark, "the selftest")
        expect(os.path.isfile(os.path.join(self.repo, "hook-ran.txt")), "codehunter did not run the post-commit hook after the commit")
        return "install/remove works, and codehunter runs a post-commit hook after `commit`"

    def dashboard_and_webhook(self) -> str:
        from . import server, triggers
        self.need_ai()
        expect(os.path.isfile(os.path.join(server.WEB_DIST, "index.html")), "the dashboard files are missing (codehunter/web/dist)")
        expect(self.run_id, "no review ran before this check")
        httpd = server.create_server("127.0.0.1", 0, self.offline)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def call(method, path, body=None, headers=None, host=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            conn.request(method, path, body=body, headers={"Host": host or f"127.0.0.1:{port}", **(headers or {})})
            reply = conn.getresponse()
            data = reply.read()
            conn.close()
            return reply.status, {k.lower(): v for k, v in reply.getheaders()}, data
        try:
            status, _, data = call("GET", "/api/health")
            expect(status == 200 and json.loads(data) == {"ok": True}, f"/api/health answered {status}")
            status, _, data = call("GET", "/api/repos")
            expect(status == 200 and any(r["id"] == self.repo_id for r in json.loads(data)), "the repository is not listed by /api/repos")
            status, _, data = call("GET", f"/api/runs/{self.run_id}")
            expect(status == 200 and json.loads(data)["files"], f"the review report was not served ({status})")
            status, headers, data = call("GET", "/")
            expect(status == 200 and b'id="root"' in data, "the dashboard page was not served")
            expect("default-src 'self'" in headers.get("content-security-policy", ""), "the dashboard is missing its security headers")
            expect(call("GET", "/api/repos", host="evil.example")[0] == 403, "a request for another website's name was not refused")
            body = json.dumps({"zen": "x"}).encode()
            unsigned = call("POST", "/webhook/github", body=body, headers={"Content-Type": "application/json", "X-GitHub-Event": "ping"})[0]
            expect(unsigned == 401, f"an unsigned webhook was answered {unsigned}, not 401")
            status, _, data = call("POST", "/webhook/github", body=body, headers={
                "Content-Type": "application/json", "X-GitHub-Event": "ping", "X-Hub-Signature-256": triggers.sign(SECRET, body)})
            expect(status == 200 and json.loads(data).get("status") == "pong", f"a correctly signed ping was answered {status}")
        finally:
            httpd.shutdown()
            httpd.server_close()
        return f"dashboard, API and webhook answered on port {port}; unsigned and foreign requests were refused"

    def own_server(self) -> str:
        """Push the sample project to hunt's own server, clone it back, and compare the commit ids."""
        from . import server
        hosted = os.path.join(self.root, "hosted")
        settings = Settings(home=os.path.join(self.root, "home"), database_url="", llm="offline", embeddings="hash",
                            redis_url="redis://127.0.0.1:9/0", webhook_secret=SECRET, hosted_dir=hosted)
        httpd = server.create_server("127.0.0.1", 0, settings)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        copy = os.path.join(self.root, "copy-from-server")
        url = f"http://127.0.0.1:{port}/Isai/selftest"
        try:
            self.codehunter("remote", "add", "origin", url)
            pushed = self.codehunter("push", "-u", "origin", "main")
            expect("new branch" in (pushed.stdout + pushed.stderr), f"the first push did not create the branch: {(pushed.stdout + pushed.stderr).strip()[:200]}")
            status = self.codehunter("status").stdout
            expect("up to date with 'origin/main'" in status, "after the push, status does not say the branch is up to date")
            proc = subprocess.run([*hooks.codehunter_command(), "clone", url, copy], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", env=self.env, timeout=180)
            expect(proc.returncode == 0, f"cloning from the server failed: {(proc.stderr or proc.stdout).strip()[:300]}")
            there = subprocess.run([*hooks.codehunter_command(), "rev-parse", "HEAD"], cwd=copy, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", env=self.env, timeout=60).stdout.strip()
            expect(there == self.head, f"the clone has commit {there[:7]}, the project has {self.head[:7]}")
            names = hosting_names(hosted)
            expect(names == [("Isai", "selftest")], f"the server lists {names}")
        finally:
            httpd.shutdown()
            httpd.server_close()
            self.codehunter("remote", "remove", "origin", check=False)
        return f"pushed the project to hunt's own server (port {port}), cloned it back: same commit {self.head[:7]}; no GitHub involved"

    def need_ai(self) -> None:
        if not self.ai_ready:
            raise Skip("needs the packages that are missing above")

    # ------------------------------------------------------------------ optional parts (real settings)
    def real_model(self, real: Settings) -> str:
        from . import pipeline
        from .settings import ensure_local_url
        from .llm import has_model, ollama_models
        self.need_ai()
        models = ollama_models(real.ollama_url)
        if models is None:
            raise Skip(f"Ollama is not running, so reviews use the built-in rules. For a real model: install Ollama, then\n"
                       f"`ollama pull {real.chat_model}` and `ollama pull {real.embed_model}`")
        ensure_local_url(real.ollama_url, real.allow_remote)
        if not has_model(models, real.chat_model):
            raise Skip(f"Ollama is running but the review model is not downloaded: ollama pull {real.chat_model}")
        embeddings = "ollama" if has_model(models, real.embed_model) else "hash"
        settings = dataclasses.replace(real, home=os.path.join(self.root, "home-model"), database_url="", llm="ollama",
                                       embeddings=embeddings, webhook_secret="")
        started = time.time()
        info, row, report = self.review(settings, force=True, timeout=900)
        expect(row["status"] in ("done", "done-with-errors"), f"the run ended as '{row['status']}'")
        problems = [n for f in report["files"] for n in f["notes"] if "could not judge" in n]
        judged = [f for f in report["files"] if f["findings"] and not any("could not judge" in n for n in f["notes"])]
        expect(judged or not problems, "the model never gave a usable answer: " + (problems[0] if problems else ""))
        modes = sorted({f["mode"] for f in report["files"]})
        totals = report["totals"]
        extra = f"; {len(problems)} judgement(s) fell back to the rules" if problems else ""
        return (f"{info['files']} files reviewed by {', '.join(modes)} (embeddings: {embeddings}) in {time.time() - started:.0f}s: "
                f"{totals['confirmed']} confirmed, {totals['dismissed']} dismissed{extra}")

    def redis_and_workers(self, real: Settings) -> str:
        from . import pipeline
        self.need_ai()
        if not pipeline.broker_up(real.redis_url):
            raise Skip(f"Redis is not running at {real.redis_url}, so reviews run in threads. To test the queue: start Redis, then `hunt worker`")
        workers = pipeline.workers_online()
        if not workers:
            raise Skip("Redis answers, but no worker is running. Open a second window and run: hunt worker")
        store = pipeline.get_runtime(real).store
        try:
            started = time.time()
            try:
                info, row, _ = self.review(real, executor="celery", force=True, timeout=240)
            except TimeoutError as exc:
                raise Failure(f"{exc}\nDoes the worker use the same CODEHUNTER_DATABASE_URL and CODEHUNTER_HOME as this window?") from None
            expect(info["executor"] == "celery", f"the review ran with '{info['executor']}', not on the workers: {info['why']}")
            expect(row["status"] == "done", f"the run ended as '{row['status']}'")
            return f"{info['queued']} files went through Redis to {len(workers)} worker(s) ({', '.join(workers)}) in {time.time() - started:.1f}s"
        finally:
            store.forget_repo(self.repo_id)

    def postgres(self, real: Settings) -> str:
        from . import pipeline
        self.need_ai()
        if not real.database_url.startswith(("postgres://", "postgresql://")):
            raise Skip("using SQLite, the default. To test PostgreSQL + pgvector set CODEHUNTER_DATABASE_URL (see the RUNBOOK)")
        store = pipeline.get_runtime(real).store
        expect(store.kind == "postgres", f"CODEHUNTER_DATABASE_URL is set, but the store opened as {store.kind}")
        try:
            info, row, report = self.review(dataclasses.replace(real, llm="offline"), force=True, timeout=300)
            expect(row["status"] == "done", f"the run ended as '{row['status']}'")
            chunks = store.counts(self.repo_id)["chunks"]
            expect(chunks > 0, "nothing was stored in the vector table")
            return f"{info['files']} files reviewed in PostgreSQL; {chunks} code pieces stored as pgvector embeddings"
        finally:
            store.forget_repo(self.repo_id)


def main(quick: bool = False, keep: bool = False) -> int:
    run = Runner()
    lab = Lab(keep)
    real = Settings.from_env()
    print("CodeHunter selftest: builds a temporary project with CodeHunter and checks the whole program on this computer.")
    print(f"Python {sys.version.split()[0]}; temporary folder {lab.root}")
    started = time.time()
    try:
        run.heading("The Git engine")
        run.step("the 7 stages", lab.stages)
        if run.step("init, add, commit, log", lab.init_and_commit) == "FAIL":
            print("\nThe Git engine failed, so the rest cannot run. Copy the output above and send it to me.")
            return 1
        run.step("real git agrees", lab.real_git_agrees)
        run.heading("Review, inside the Git commands (no model and no database server needed)")
        run.step("commit and status", lab.commit_and_status_report)
        run.step("packages", lab.packages)
        run.step("scan", lab.scan)
        run.step("review + helper function", lab.first_review)
        run.step("log and show", lab.history_shows_review)
        run.step("nothing changed", lab.nothing_changed)
        run.step("one file changed", lab.one_file_changed)
        run.step("fixing a finding", lab.fix_removes_findings)
        run.step("auto on / off", lab.hooks_work)
        run.step("dashboard + webhook", lab.dashboard_and_webhook)
        run.step("your own server", lab.own_server)
        run.heading("Optional parts (your real settings; skipped when not set up)")
        if quick:
            for label in ("real Ollama model", "Redis + workers", "PostgreSQL + pgvector"):
                run.step(label, lambda: (_ for _ in ()).throw(Skip("skipped by --quick")))
        else:
            run.step("real Ollama model", lambda: lab.real_model(real))
            run.step("Redis + workers", lambda: lab.redis_and_workers(real))
            run.step("PostgreSQL + pgvector", lambda: lab.postgres(real))
    finally:
        lab.cleanup()
    c = run.count
    print(f"\n{c['ok']} passed, {c['skip']} skipped, {c['FAIL']} failed in {time.time() - started:.0f}s.")
    if c["FAIL"]:
        print("Copy everything above and send it to me; the line marked FAIL says what went wrong.")
        return 1
    print("Everything that could be checked on this computer works." + (" Skipped parts are optional." if c["skip"] else ""))
    return 0
