
from __future__ import annotations

from . import analysis


def project_rollup(store, repo_id: str, include_low: bool = False, min_lines: int = 6) -> dict:
    facts = store.facts_for(repo_id, analysis.FACTS_VERSION)
    blobs = store.file_map(repo_id)
    clones = analysis.find_clones(facts, min_lines=min_lines)
    for clone in clones:
        clone["id"] = analysis.clone_id(clone, blobs)
    return {"dead": analysis.dead_functions(facts, include_low), "clones": clones, "files": len(facts)}


def slice_for(rollup: dict, path: str) -> dict:
    return {"dead": [d for d in rollup["dead"] if d["path"] == path],
            "clones": [c for c in rollup["clones"] if any(o["path"] == path for o in c["occurrences"])]}
