"""Incremental indexing: bring the memory up to date with a commit by doing work only for files that changed.

codehunter stores every file as a blob whose id is a hash of its contents, so "did this file change?" is a string
comparison: the blob id in the new commit's tree against the blob id recorded the last time we indexed. Nothing
is read, parsed or embedded for a file whose blob id is unchanged. A file that was only renamed keeps its blob
id, so it is not re-embedded either; identical contents in two paths are embedded once.
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field

from . import analysis
from .chunks import chunk_file
from .embeddings import HashingEmbedder

SKIP_DIRS = {"node_modules", "vendor", "dist", "build", ".git", ".hunt", "__pycache__", ".venv", "venv", "site-packages", ".tox", "target", "migrations"}
MAX_EMBED_CHARS = 6000


def repo_id_for(repo) -> str:
    """A stable id for a working copy: its folder name plus a short hash of its real path.

    The real path, so that one folder has one id however it is reached: a program started inside the folder sees its
    real location, while another one may have been handed a path through a symlink (on macOS the temporary folders
    /var/... are really /private/var/...). With the plain path the two would keep their reviews apart."""
    root = os.path.realpath(repo.work_tree)
    digest = hashlib.blake2b(os.path.normcase(root).encode(), digest_size=4).hexdigest()
    return f"{os.path.basename(root) or 'repo'}-{digest}"


def eligible(path: str, mode: str) -> bool:
    if mode not in ("100644", "100755"):
        return False                                      # skip symlinks and submodules
    parts = path.split("/")
    if any(p in SKIP_DIRS for p in parts[:-1]) or parts[-1].endswith((".min.js", ".min.css", ".lock")):
        return False
    return analysis.language_of(path) is not None


@dataclass
class Plan:
    commit: str
    files: dict[str, str] = field(default_factory=dict)       # path -> blob (every eligible file in the commit)
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    renamed: dict[str, str] = field(default_factory=dict)     # new path -> old path (same blob, new place)

    @property
    def changed(self) -> list[str]:
        """Files whose contents are new to this repository: these are the ones that get (re)reviewed."""
        return sorted(set(self.added) | set(self.modified))

    def summary(self) -> dict:
        return {"files": len(self.files), "added": len(self.added), "modified": len(self.modified),
                "unchanged": len(self.unchanged), "removed": len(self.removed), "renamed": len(self.renamed)}


def plan_commit(repo, store, repo_id: str, commit_sha: str) -> Plan:
    """Compare the commit's tree with what is already indexed. Reads no file contents."""
    commit = repo.read_commit(commit_sha)
    flat = repo.flatten_tree(commit.tree)
    plan = Plan(commit=commit_sha)
    plan.files = {p: sha for p, (mode, sha) in flat.items() if eligible(p, mode)}
    stored = store.file_map(repo_id)
    gone = {p: b for p, b in stored.items() if p not in plan.files}
    for path, blob in sorted(plan.files.items()):
        if stored.get(path) == blob:
            plan.unchanged.append(path)
        elif path in stored:
            plan.modified.append(path)
        else:
            old = next((p for p, b in sorted(gone.items()) if b == blob and p not in plan.renamed.values()), None)
            if old is not None:
                plan.renamed[path] = old
            else:
                plan.added.append(path)
    plan.removed = sorted(p for p in gone if p not in plan.renamed.values())
    return plan


def ensure_blob(store, embedder, blob: str, path: str, data: bytes) -> dict:
    """Analyse and embed one file's contents unless that has already been done for this exact blob."""
    out = {"analysed": 0, "embedded_chunks": 0, "cached": 0}
    version = store.blob_version(blob)
    if version == analysis.FACTS_VERSION:
        out["cached"] = 1
        return out
    facts = analysis.analyze(path, data)
    out["analysed"] = 1
    if version is not None:                                    # only the analysis rules changed; keep the embeddings
        store.put_facts(blob, facts, analysis.FACTS_VERSION)
        return out
    chunks = []
    if facts is not None and facts.get("lang") in ("python", "code"):
        chunks = chunk_file(path, analysis.decode_source(data))
    vectors = embedder.embed_documents([c.text[:MAX_EMBED_CHARS] for c in chunks]) if chunks else []
    store.put_blob(blob, facts, chunks, vectors, f"{embedder.name}/{embedder.dim}", analysis.FACTS_VERSION)
    out["embedded_chunks"] = len(chunks)
    return out


def index_commit(repo, store, embedder=None, repo_id: str | None = None, commit: str | None = None) -> dict:
    """Index a commit (default HEAD). Returns the plan summary plus how much work was actually done."""
    started = time.time()
    embedder = embedder or HashingEmbedder()
    repo_id = repo_id or repo_id_for(repo)
    commit_sha = repo.resolve_commit(commit or "HEAD")
    store.register_repo(repo_id, repo.work_tree, os.path.basename(repo.work_tree))
    reset = store.use_embedder(embedder.name, embedder.dim)
    plan = plan_commit(repo, store, repo_id, commit_sha)
    totals = {"analysed": 0, "embedded_chunks": 0, "cached": 0}
    sizes: dict[str, int] = {}
    ready = store.current_blobs(analysis.FACTS_VERSION)
    repair = [p for p in plan.unchanged if plan.files[p] not in ready]      # embedder changed, rules updated, or an earlier run died
    todo = plan.added + plan.modified + list(plan.renamed) + repair
    for path in todo:
        blob = plan.files[path]
        data = repo.objects.read(blob)[1]
        sizes[path] = len(data)
        for k, v in ensure_blob(store, embedder, blob, path, data).items():
            totals[k] += v
    upserts = {p: (plan.files[p], analysis.language_of(p) or "", sizes[p]) for p in todo}
    store.set_files(repo_id, upserts, plan.removed + list(plan.renamed.values()))
    removed_blobs = store.gc()
    return {"repo": repo_id, "commit": commit_sha, **plan.summary(), **totals, "repaired": len(repair), "embedder": embedder.name,
            "embedder_reset": reset, "forgotten": removed_blobs, "touched": todo, "seconds": round(time.time() - started, 3), "plan": plan}
