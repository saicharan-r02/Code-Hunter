
from __future__ import annotations

import os

from . import indexer
from .settings import Settings


def _open_store(settings: Settings):
    from .store import Store
    url = settings.db_url
    if url.startswith("sqlite:///") and not os.path.isfile(url[len("sqlite:///"):]):
        return None
    return Store(url)


def _line(report: dict) -> str:
    totals, run = report["totals"], report["run"]
    open_findings = totals["confirmed"] + totals["unverified"]
    kinds = ", ".join(f"{n} {kind}" for kind, n in sorted(totals["by_kind"].items()))
    head = f"{open_findings} finding{'s' if open_findings != 1 else ''}" if open_findings else "no findings"
    return f"{head}{' (' + kinds + ')' if kinds else ''}, run {run['id']}"


def reviews_by_commit(repo, limit: int = 200, settings: Settings | None = None, only: str | None = None) -> dict[str, str]:
    try:
        from .report import run_report
        store = _open_store(settings or Settings.from_env())
        if store is None:
            return {}
        try:
            repo_id = indexer.repo_id_for(repo)
            found: dict[str, str] = {}
            for row in store.runs(repo_id, limit):            # Keep the newest completed run for each commit.
                if row["commit_sha"] in found or row["status"] not in ("done", "done-with-errors"):
                    continue
                if only and row["commit_sha"] != only:
                    continue
                report = run_report(store, row["id"])
                if report:
                    found[row["commit_sha"]] = _line(report)
            return found
        finally:
            if store is not None:
                store.close()
    except Exception:
        return {}


def review_of(repo, sha: str, settings: Settings | None = None) -> str | None:
    return reviews_by_commit(repo, settings=settings, only=sha).get(sha)
